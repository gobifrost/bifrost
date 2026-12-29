"""Queue reuse must be supported by matching, successful GitHub-hosted evidence."""

import json
from unittest.mock import Mock

import pytest

from scripts import verified_pr_checks as evidence

BASE, HEAD, MERGE, QUEUE = (char * 40 for char in "abcd")
REPO = "example/repo"
GROUP = dict(
    base_sha=BASE,
    head_sha=QUEUE,
    base_ref="refs/heads/main",
    head_ref=f"refs/heads/gh-readonly-queue/main/pr-42-{BASE}",
)


@pytest.fixture
def responses():
    run = dict(
        event="pull_request",
        head_sha=HEAD,
        path=evidence.CI_WORKFLOW_PATH,
        head_repository={"full_name": REPO},
        conclusion="success",
        run_attempt=1,
        id=17,
    )
    jobs = [
        dict(
            name=name,
            conclusion="success",
            steps=[
                dict(name="Test", conclusion="success"),
                dict(name=f"Verified PR 42 {MERGE}", conclusion="success"),
                dict(name="Report verified PR results", conclusion="skipped"),
            ],
        )
        for name in evidence.CHECKS
    ]
    return {
        "pulls/42": dict(
            head=dict(sha=HEAD, repo={"full_name": REPO}), base=dict(ref="main")
        ),
        **{
            f"contents/{evidence.CI_WORKFLOW_PATH}?ref={sha}": dict(sha="workflow")
            for sha in (HEAD, BASE, QUEUE)
        },
        f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100": dict(
            total_count=1, workflow_runs=[run]
        ),
        "actions/runs/17/jobs?per_page=100": dict(total_count=len(jobs), jobs=jobs),
        f"git/commits/{MERGE}": dict(
            parents=[dict(sha=BASE), dict(sha=HEAD)], tree=dict(sha="tree")
        ),
        f"git/commits/{QUEUE}": dict(tree=dict(sha="tree")),
    }


@pytest.mark.parametrize(
    "case",
    [
        "match",
        "fork",
        "workflow",
        "missing",
        "duplicate",
        "failed",
        "skipped",
        "rerun",
        "different_tree",
        "new_base",
        "new_head",
        "wrong_pr",
        "wrong_run",
        "outage",
        "stack",
    ],
)
def test_queue_evidence(case, responses, monkeypatch, tmp_path):
    jobs = responses["actions/runs/17/jobs?per_page=100"]["jobs"]
    run = next(
        v["workflow_runs"][0] for v in responses.values() if "workflow_runs" in v
    )
    group = GROUP.copy()
    if case == "fork":
        responses["pulls/42"]["head"]["repo"]["full_name"] = "fork/repo"
    elif case == "workflow":
        responses[f"contents/{evidence.CI_WORKFLOW_PATH}?ref={QUEUE}"]["sha"] = (
            "changed"
        )
    elif case == "missing":
        jobs.pop()
    elif case == "duplicate":
        jobs[1] = jobs[0]
    elif case == "failed":
        jobs[0]["conclusion"] = "failure"
    elif case == "skipped":
        jobs[0]["steps"][0]["conclusion"] = "skipped"
    elif case == "rerun":
        run["run_attempt"] = 2
    elif case == "different_tree":
        responses[f"git/commits/{QUEUE}"]["tree"]["sha"] = "different"
    elif case in ("new_base", "new_head"):
        responses[f"git/commits/{MERGE}"]["parents"][int(case == "new_head")]["sha"] = (
            QUEUE
        )
    elif case == "wrong_pr":
        for job in jobs:
            job["steps"][1]["name"] = f"Verified PR 43 {MERGE}"
    elif case == "wrong_run":
        run["event"] = "push"
    elif case == "stack":
        group["head_ref"] += "-extra"

    def fetch(url):
        if case == "outage":
            raise TimeoutError()
        return responses[url.removeprefix(f"https://api.github.com/repos/{REPO}/")]

    event, out = tmp_path / "event", tmp_path / "output"
    event.write_text(json.dumps(dict(merge_group=group)))
    out.touch()
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(evidence, "_github_json", Mock(side_effect=fetch))
    evidence.main()
    assert out.read_text() == ("run_id=17\n" if case == "match" else "")
