"""
Memory accounting for local and remote execution supervisors.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

@dataclass
class _MemoryWarnings:
    no_cgroup: bool = False


_warnings = _MemoryWarnings()


def memory_stop_growth_bytes(
    sampled_growth_bytes: int | None,
    *,
    sole_workload: bool,
    budget_growth_bytes: int | None,
) -> int | None:
    """Use the budget estimate only when the stopped workload owned it alone."""
    if sole_workload and budget_growth_bytes is not None:
        return max(sampled_growth_bytes or 0, budget_growth_bytes)
    return sampled_growth_bytes


def get_cgroup_memory() -> tuple[int, int]:
    """
    Read working-set and max memory from cgroup v2.

    The working set is total charged ``memory.current`` minus inactive file
    cache from ``memory.stat``. This retains kernel, socket and shared-memory
    charges omitted by an ``anon + active_file`` approximation. It is a sampled
    pressure estimate, not an exact measure of unreclaimable memory.

    Returns:
        Tuple of (working_set_bytes, max_bytes). Working set is -1 when its
        counters are unavailable or invalid. Max is -1 when ``memory.max`` is
        unset ("max") or unreadable; callers retain their host-memory policy.
    """
    cgroup_current = Path("/sys/fs/cgroup/memory.current")
    cgroup_stat = Path("/sys/fs/cgroup/memory.stat")
    cgroup_max = Path("/sys/fs/cgroup/memory.max")

    if not cgroup_current.exists() or not cgroup_stat.exists():
        if not _warnings.no_cgroup:
            logger.warning(
                "cgroup v2 memory files not found - executors size themselves "
                "from the host's memory. This is expected on macOS local development."
            )
            _warnings.no_cgroup = True
        return (-1, -1)

    try:
        with open(cgroup_current) as f:
            total_current = int(f.read().strip())
        inactive_file = None
        with open(cgroup_stat) as f:
            for line in f:
                key, _, value = line.partition(" ")
                if key == "inactive_file":
                    inactive_file = int(value.strip())
                    break
        if inactive_file is None:
            logger.warning(
                "cgroup memory.stat missing inactive_file key - "
                "working-set calculation unavailable"
            )
            return (-1, -1)
        if total_current < 0 or inactive_file < 0:
            raise ValueError("cgroup memory counters must be non-negative")
        # The counters are sampled separately; clamp a transient negative delta.
        current = max(total_current - inactive_file, 0)
    except (OSError, ValueError) as e:
        logger.warning(f"Failed to read cgroup memory accounting: {e}")
        return (-1, -1)

    limit = -1
    if cgroup_max.exists():
        try:
            with open(cgroup_max) as f:
                max_raw = f.read().strip()
            if max_raw == "max":
                if not _warnings.no_cgroup:
                    logger.warning(
                        "cgroup memory.max is 'max' (no limit) - executors size "
                        "themselves from the host's memory."
                    )
                    _warnings.no_cgroup = True
            else:
                limit = int(max_raw)
        except (OSError, ValueError) as e:
            logger.warning(f"Failed to read cgroup memory.max: {e}")

    return (current, limit)


def host_memory_bytes() -> int:
    """Return host physical memory without importing application settings."""
    with open("/proc/meminfo") as meminfo:
        for line in meminfo:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    raise RuntimeError("/proc/meminfo has no MemTotal")


def effective_memory_sample() -> tuple[int, int]:
    """Use cgroup usage with the host limit when a cgroup is unbounded.

    This is the same policy used by ``memory_requests.measure_budget``. It
    keeps Compose and other unbounded installations runnable while preserving
    cgroup working-set telemetry whenever it is available.
    """
    current, limit = get_cgroup_memory()
    return max(current, 0), limit if limit > 0 else host_memory_bytes()


def memory_pressure_ratio() -> float:
    """Use host-used pressure when the cgroup has no finite limit."""
    current, limit = get_cgroup_memory()
    if current >= 0 and limit > 0:
        return current / limit
    values: dict[str, int] = {}
    with open("/proc/meminfo") as meminfo:
        for line in meminfo:
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0]) * 1024
    return (values["MemTotal"] - values["MemAvailable"]) / values["MemTotal"]
