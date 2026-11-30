"""Check newly selected npm and PyPI lockfile versions against OSV."""

from __future__ import annotations

import json
from pathlib import PurePosixPath
import re
import subprocess
import sys
from urllib.request import Request, urlopen

Package = tuple[str, str, str]
PYTHON_PIN = re.compile(r"^([a-zA-Z0-9_.-]+)(?:\[[^]]+\])?==([^\s;\\]+)", re.MULTILINE)


def packages(path: str, content: str) -> set[Package]:
    if PurePosixPath(path).name == "package-lock.json":
        tree = json.loads(content)["packages"]
        return {
            ("npm", entry.get("name") or location.rsplit("node_modules/", 1)[1], entry["version"])
            for location, entry in tree.items()
            if "node_modules/" in location and not entry.get("link") and "version" in entry
        }

    return {
        ("PyPI", re.sub(r"[-_.]+", "-", name).lower(), version)
        for name, version in PYTHON_PIN.findall(content)
    }


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True)


def added_packages(base: str) -> dict[Package, list[str]]:
    lockfiles = [":(glob)**/package-lock.json", "requirements.lock", "requirements-*.lock"]
    paths = git("diff", "--name-only", "-z", "--no-renames", "--diff-filter=AMT",
                base, "HEAD", "--", *lockfiles).split("\0")
    by_package: dict[Package, list[str]] = {}
    for path in filter(None, paths):
        previous = subprocess.run(["git", "show", f"{base}:{path}"],
                                  capture_output=True, text=True)
        old = packages(path, previous.stdout) if previous.returncode == 0 else set()
        new = packages(path, git("show", f"HEAD:{path}"))
        for package in new - old:
            by_package.setdefault(package, []).append(path)
    return by_package


def query(packages_to_check: list[Package]) -> dict[Package, set[str]]:
    findings: dict[Package, set[str]] = {}
    for start in range(0, len(packages_to_check), 100):
        pending = [(package, None) for package in packages_to_check[start:start + 100]]
        while pending:
            requests = []
            for (ecosystem, name, version), token in pending:
                item = {"package": {"name": name, "ecosystem": ecosystem}, "version": version}
                if token:
                    item["page_token"] = token
                requests.append(item)
            request = Request("https://api.osv.dev/v1/querybatch",
                              data=json.dumps({"queries": requests}).encode(),
                              headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=30) as response:  # noqa: S310
                results = json.load(response)["results"]
            next_page = []
            for (package, token), result in zip(pending, results, strict=True):
                for vulnerability in result.get("vulns", []):
                    findings.setdefault(package, set()).add(vulnerability["id"])
                if next_token := result.get("next_page_token"):
                    if next_token == token:
                        raise ValueError("OSV returned the same pagination token twice")
                    next_page.append((package, next_token))
            pending = next_page
    return findings


def main(base: str) -> int:
    base = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    changes = added_packages(base)
    findings = query(sorted(changes))
    for (ecosystem, name, version), identifiers in sorted(findings.items()):
        for identifier in sorted(identifiers):
            paths = ", ".join(changes[(ecosystem, name, version)])
            print(f"{paths}: {ecosystem} {name} {version} https://osv.dev/{identifier}")
    print(f"Checked {len(changes)} changed npm and PyPI versions, {len(findings)} affected.")
    return int(bool(findings))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: dependency_advisories.py <base-commit>")
    raise SystemExit(main(sys.argv[1]))
