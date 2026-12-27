#!/usr/bin/env python3
"""Match CodeQL findings and their data flows against the PR diff."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote


def changed_lines(diff: str) -> dict[str, list[list[int]]]:
    ranges: dict[str, list[list[int]]] = {}
    path: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:]
        elif line.startswith("+++ /dev/null"):
            path = None
        elif line.startswith("@@ ") and path is not None:
            match = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2) or "1")
                if count:
                    ranges.setdefault(path, []).append([start, start + count - 1])
    return ranges


def worktree_ranges(base: str) -> dict[str, list[list[int]]]:
    diff = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--no-renames", "--unified=0", base, "--"],
        check=True, capture_output=True, text=True,
    ).stdout
    ranges = changed_lines(diff)
    root = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], text=True,
    ).strip())
    for path in subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], text=True,
    ).splitlines():
        if path not in ranges and (root / path).is_file():
            count = len((root / path).read_bytes().splitlines())
            if count:
                ranges[path] = [[1, count]]
    return ranges


def location_span(location: dict) -> tuple[str, int | None, int | None] | None:
    physical = location.get("physicalLocation", {})
    uri = physical.get("artifactLocation", {}).get("uri")
    region = physical.get("region", {})
    start = region.get("startLine")
    if uri is None:
        return None
    return unquote(uri).removeprefix("./"), start, region.get("endLine", start)


def findings(sarif: dict, ranges: dict | None, query: str):
    def changed(span: tuple[str, int | None, int | None]) -> bool:
        path, start, end = span
        if ranges is None:
            return True
        return start is not None and end is not None and any(
            first <= end and start <= last for first, last in ranges.get(path, [])
        )

    for run in sarif["runs"]:
        for result in run.get("results", []):
            if query and result["ruleId"] != query:
                continue
            primary = [span for loc in result.get("locations", []) if (span := location_span(loc))]
            if not primary:
                continue
            match = next((span for span in primary if changed(span)), None)
            # A new caller can send sensitive input to a pre-existing log statement.
            # Report the primary location once, even when several steps changed.
            if match is None and any(
                changed(span)
                for flow in result.get("codeFlows", [])
                for thread in flow.get("threadFlows", [])
                for step in thread.get("locations", [])
                if (span := location_span(step.get("location", {})))
            ):
                match = primary[0]
            if match:
                yield result["ruleId"], match[0], match[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--sarif", type=Path)
    parser.add_argument("--query", default="")
    parser.add_argument("--fail-on-alerts", action="store_true")
    args = parser.parse_args()
    ranges = worktree_ranges(args.base) if args.base else None
    if args.sarif is None:
        print(json.dumps(ranges))
        return
    matches = sorted(findings(json.loads(args.sarif.read_text()), ranges, args.query),
                     key=lambda match: (match[1], match[2] or 0, match[0]))
    for rule, path, line in matches:
        print(f"{path}:{line or 1}: {rule}")
    print(f"CodeQL findings in scope: {len(matches)}")
    if matches and args.fail_on_alerts:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
