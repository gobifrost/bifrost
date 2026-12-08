"""E2E: a file's stat version follows its stored content.

Cloud stat reuses a content digest while the stored object is unchanged. A
same-size rewrite must still report the new content's version, and a guarded
write must still refuse the replaced version.
"""

from __future__ import annotations

import uuid

import pytest

from shared.file_access import content_version
from tests.e2e.file_policy_helpers import grant_file_policy

pytestmark = pytest.mark.e2e

LOCATION = "reports"


def test_stat_version_follows_same_size_rewrites(e2e_client, platform_admin):
    headers = platform_admin.headers
    grant_file_policy(e2e_client, headers, location=LOCATION, scope="global", allow_all=True)
    path = f"stat_versions_{uuid.uuid4().hex[:8]}/state.json"
    target = {"path": path, "location": LOCATION, "mode": "cloud", "scope": "global"}

    def write(content: str, expected_version: str | None = None):
        return e2e_client.post(
            "/api/files/write", headers=headers,
            json={**target, "content": content, "expected_version": expected_version},
        )

    def stat() -> dict:
        response = e2e_client.post("/api/files/stat", headers=headers, json=target)
        assert response.status_code == 200, response.text
        return response.json()

    try:
        created = write("first")
        assert created.status_code == 204, created.text
        first = stat()
        assert first["version"] == content_version(b"first")
        repeated = stat()
        assert repeated == first

        replaced = write("other", expected_version=first["version"])
        assert replaced.status_code == 204, replaced.text
        current = stat()
        assert current["version"] == content_version(b"other")

        stale = write("again", expected_version=first["version"])
        assert stale.status_code == 409, stale.text
        after_conflict = stat()
        assert after_conflict["version"] == content_version(b"other")
    finally:
        e2e_client.post(
            "/api/files/delete", headers=headers,
            json={**target, "expected_version": None},
        )
