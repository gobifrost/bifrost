"""CPU capacity visible to a Linux worker, in logical cores."""

import os

from src.services.execution import cgroup


def effective_cpu_capacity() -> float | None:
    """Use the tightest visible cgroup v2 quota and the worker's CPU affinity.

    Without a finite quota, affinity describes the accessible CPUs, including
    a VM's vCPUs. It is a ceiling on shared hosts. None means the system
    could not supply a trustworthy sample.
    """
    group = cgroup.current_cgroup()
    if group is None:
        return None
    try:
        capacity = float(len(os.sched_getaffinity(0)))
        for directory in (group, *group.parents):
            try:
                quota, period = (directory / "cpu.max").read_text().split()
            except FileNotFoundError:
                # The root group and groups without this controller have no
                # local limit. A visible parent can still have one.
                pass
            else:
                period_us = int(period)
                if period_us <= 0:
                    return None
                if quota != "max":
                    capacity = min(capacity, int(quota) / period_us)
            if directory == cgroup.CGROUP_ROOT:
                break
    except (AttributeError, OSError, ValueError):
        return None
    return capacity if capacity > 0 else None
