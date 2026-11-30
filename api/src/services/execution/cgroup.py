"""Resolve the worker's cgroup on the standard Linux cgroup v2 mount."""

from functools import cache
from pathlib import Path

CGROUP_ROOT = Path("/sys/fs/cgroup")
CGROUP_MEMBERSHIP = Path("/proc/self/cgroup")


@cache
def current_cgroup() -> Path | None:
    """Return the process's group relative to its cgroup namespace."""
    try:
        for line in CGROUP_MEMBERSHIP.read_text().splitlines():
            if not line.startswith("0::/"):
                continue
            path = Path(line.removeprefix("0::"))
            if ".." in path.parts:
                return None
            group = CGROUP_ROOT / path.relative_to("/")
            return group if group.is_dir() else None
    except OSError:
        return None
    return None
