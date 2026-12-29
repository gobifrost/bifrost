"""Reuse completed PR checks only for an identical, single-PR queue candidate."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.verify_merge_candidate import CI_WORKFLOW_PATH, _github_json

CHECKS = {
    "Lint & Type Check",
    "Unit Tests",
    "Client Unit Tests",
    "Windows Credential Storage",
}
SHA = r"[0-9a-f]{40}"


def verified_run(
    repo: str, group: dict[str, Any], fetch: Callable[[str], dict[str, Any]]
) -> int | None:
    base, candidate = group["base_sha"], group["head_sha"]
    if group["base_ref"] not in {"main", "refs/heads/main"} or not all(
        re.fullmatch(SHA, sha) for sha in (base, candidate)
    ):
        return None
    match = re.fullmatch(
        rf"refs/heads/gh-readonly-queue/main/pr-([0-9]+)-{base}", group["head_ref"]
    )
    if not match:
        return None
    number = int(match[1])

    def read(path: str) -> dict[str, Any]:
        return fetch(f"https://api.github.com/repos/{repo}/{path}")

    pr = read(f"pulls/{number}")
    head = pr["head"]["sha"]
    if (
        pr["base"]["ref"] != "main"
        or pr["head"]["repo"]["full_name"] != repo
        or not re.fullmatch(SHA, head)
    ):
        return None

    # Never trust evidence from a PR that rewrote the workflow producing it.
    workflow = f"contents/{CI_WORKFLOW_PATH}?ref="
    trusted = read(workflow + base)["sha"]
    if any(read(workflow + sha)["sha"] != trusted for sha in (candidate, head)):
        return None
    runs = read(
        f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100"
    )
    if runs["total_count"] != 1:
        return None
    (run,) = runs["workflow_runs"]
    if (
        run["event"] != "pull_request"
        or run["path"] != CI_WORKFLOW_PATH
        or run["head_sha"] != head
        or run["head_repository"]["full_name"] != repo
        or run["conclusion"] != "success"
        or run["run_attempt"] != 1
    ):
        return None
    run_id = int(run["id"])
    jobs = read(f"actions/runs/{run_id}/jobs?per_page=100")
    if jobs["total_count"] != len(jobs["jobs"]):
        return None
    # Run head_sha is the branch tip. The checkout is GitHub's PR merge commit.
    # Read GitHub-recorded step names, never artifacts or PR-supplied logs.
    markers = set()
    for name in CHECKS:
        (job,) = [j for j in jobs["jobs"] if j["name"] == name]
        if job["conclusion"] != "success":
            return None
        (marker,) = [
            s["name"] for s in job["steps"] if s["name"].startswith("Verified PR ")
        ]
        if not all(
            s["conclusion"] == "success"
            for s in job["steps"]
            if s["name"] != "Report verified PR results"
            and not s["name"].startswith("Post ")
        ):
            return None
        markers.add(marker)
    if len(markers) != 1:
        return None
    proof = re.fullmatch(rf"Verified PR {number} ({SHA})", markers.pop())
    if not proof:
        return None
    tested = read(f"git/commits/{proof[1]}")
    if [p["sha"] for p in tested["parents"]] != [base, head]:
        return None
    if tested["tree"]["sha"] != read(f"git/commits/{candidate}")["tree"]["sha"]:
        return None
    return run_id


def main() -> None:
    try:
        group = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())[
            "merge_group"
        ]
        run_id = verified_run(os.environ["GITHUB_REPOSITORY"], group, _github_json)
    except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
        print(f"PR evidence unavailable ({type(exc).__name__}). Running checks.")
        return
    if run_id:
        print(f"Verified identical PR tree in run {run_id}")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print(f"run_id={run_id}", file=output)
    else:
        print("No matching successful PR run. Running checks.")


if __name__ == "__main__":
    main()
