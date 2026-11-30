import os

import pytest

from src.services.execution import cgroup
from src.services.execution.cpu_capacity import effective_cpu_capacity


@pytest.fixture
def worker_cgroup(tmp_path, monkeypatch):
    root = tmp_path / "cgroup"
    root.mkdir()
    membership = tmp_path / "membership"
    monkeypatch.setattr(cgroup, "CGROUP_ROOT", root)
    monkeypatch.setattr(cgroup, "CGROUP_MEMBERSHIP", membership)
    cgroup.current_cgroup.cache_clear()
    yield root, membership
    cgroup.current_cgroup.cache_clear()


@pytest.mark.parametrize(
    "membership, visible_cpus, quota, parent_quota, expected",
    [
        ("/", 8, "50000 100000", None, 0.5),
        ("/", 8, "200000 100000", None, 2.0),
        ("/", 1, "max 100000", None, 1.0),
        ("/", 1, None, None, 1.0),
        ("/", 2, "400000 100000", None, 2.0),
        ("/slice/worker", 8, "max 100000", "150000 100000", 1.5),
        ("/slice/worker", 8, "50000 100000", "150000 100000", 0.5),
        ("/", 8, "broken", None, None),
        ("/", 8, "50000 0", None, None),
        ("/", 8, "0 100000", None, None),
    ],
)
def test_effective_worker_capacity(
    monkeypatch, worker_cgroup, membership, visible_cpus, quota, parent_quota, expected
):
    root, membership_file = worker_cgroup
    membership_file.write_text(f"0::{membership}\n")
    group = root / membership.lstrip("/")
    group.mkdir(parents=True, exist_ok=True)
    if quota is not None:
        (group / "cpu.max").write_text(quota)
    if parent_quota is not None:
        (group.parent / "cpu.max").write_text(parent_quota)
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(visible_cpus)))
    assert effective_cpu_capacity() == expected


@pytest.mark.parametrize("membership", ["2:cpu:/worker\n", "0::/missing\n", "0::/../\n"])
def test_unknown_group_has_no_capacity(worker_cgroup, membership):
    _, membership_file = worker_cgroup
    membership_file.write_text(membership)
    assert effective_cpu_capacity() is None
