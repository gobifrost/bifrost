#!/usr/bin/env python3
"""Print the e2e test files for one shard of an N-shard split.

Usage:
    scripts/e2e_shard.py --shard-id 1 --total 3

Allocate whole files by measured duration. New files are estimated from
source size. The generated snapshot keeps CI and local assignment identical.

Print one path per line on stdout, suitable for piping into ./test.sh.
"""

import argparse
from collections import defaultdict
import json
from statistics import median
import sys
from xml.etree import ElementTree
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
API_ROOT = REPO_ROOT / "api"
TESTS_ROOT = API_ROOT / "tests" / "e2e"
TIMINGS = Path(__file__).with_name("e2e_timings.json")


def file_weights(files: list[str], timings: Mapping[str, int]) -> dict[str, int]:
    sizes = {file: (API_ROOT / file).stat().st_size for file in files}
    rates = [timings[file] / size for file, size in sizes.items()
             if timings.get(file, 0) > 100 and size]
    if not rates:
        return sizes
    rate = median(rates)
    return {file: max(100, timings.get(file, round(size * rate)))
            for file, size in sizes.items()}


def collect_timings(files: list[str], reports: list[Path]) -> dict[str, int]:
    modules = {file.removesuffix(".py").replace("/", "."): file for file in files}
    seconds: dict[str, float] = defaultdict(float)
    for report in reports:
        root = ElementTree.parse(report)
        if root.findall(".//failure") or root.findall(".//error"):
            raise ValueError(f"Cannot collect shard timings from a failing report: {report}")
        for case in root.iter("testcase"):
            module = case.attrib["classname"]
            while module and module not in modules:
                module = module.rpartition(".")[0]
            if module:
                seconds[modules[module]] += float(case.attrib["time"])
    if not seconds:
        raise ValueError("No E2E cases matched the timing reports")
    return {file: max(100, round(value * 1000)) for file, value in seconds.items()}


def collect_test_files() -> list[str]:
    # Paths are relative to api/ so they are valid as pytest args inside the
    # test-runner container (CWD=/app, which maps to ./api/ on the host).
    out = []
    for p in sorted(TESTS_ROOT.rglob("test_*.py")):
        rel = p.relative_to(API_ROOT)
        out.append(str(rel))
    return out


def split(
    files: list[str], total: int, sizes: Mapping[str, int] | None = None
) -> list[list[str]]:
    """Place the heaviest files first into the least loaded shard."""
    if sizes is None:
        sizes = {file: (API_ROOT / file).stat().st_size for file in files}
    shards: list[list[str]] = [[] for _ in range(total)]
    weights: list[int] = [0] * total
    for file in sorted(files, key=lambda file: (-sizes[file], file)):
        index = min(range(total), key=lambda i: (weights[i], len(shards[i]), i))
        shards[index].append(file)
        weights[index] += sizes[file]

    for s in shards:
        s.sort()
    return shards


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard-id", type=int, help="1-indexed shard id")
    ap.add_argument("--total", type=int, help="total shard count")
    ap.add_argument("--record", type=Path, nargs="+", metavar="JUNIT",
                    help="replace the timing snapshot from all successful shard reports")
    args = ap.parse_args()

    files = collect_test_files()
    if args.record:
        TIMINGS.write_text(json.dumps(collect_timings(files, args.record), indent=2,
                                      sort_keys=True) + "\n")
        return 0
    if args.shard_id is None or args.total is None or not 1 <= args.shard_id <= args.total:
        ap.error("shard-id must be in 1..total")
    if not files:
        print(f"no test files found under {TESTS_ROOT}", file=sys.stderr)
        return 1

    timings = json.loads(TIMINGS.read_text())
    shards = split(files, args.total, file_weights(files, timings))
    for f in shards[args.shard_id - 1]:
        print(f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
