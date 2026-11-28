"""Run the portable CI jobs against immutable copies of a committed candidate."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
from threading import Lock
import time

from scripts.e2e_shard import collect_test_files, file_weights, split, TIMINGS

JOBS = ("e2e-1", "e2e-2", "e2e-3", "unit", "codeql-python", "lint",
        "browser", "client-unit", "codeql-javascript-typescript", "azure", "codeql-actions")
CI = "scripts/ci-check.sh"


def uses_stack(job: str) -> bool:
    return job.startswith("e2e-") or job in {"unit", "azure", "browser"}


def next_job(pending: list[str], active: list[str]) -> str | None:
    stacks_in_use = sum(map(uses_stack, active))
    return next((job for job in pending if stacks_in_use < 3 or not uses_stack(job)), None)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def candidate() -> tuple[str, str]:
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Commit the candidate and clean the worktree before preflight.")
    git("fetch", "--quiet", "origin", "main")
    base, head = git("rev-parse", "origin/main", "HEAD").splitlines()
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head]).returncode:
        raise ValueError("Incorporate the current origin/main before preflight.")
    return base, head


def job_order() -> tuple[str, ...]:
    files = collect_test_files()
    weights = file_weights(files, json.loads(TIMINGS.read_text()))
    shards = split(files, 3, weights)
    e2e = sorted(range(3), key=lambda i: -sum(weights[f] for f in shards[i]))
    return ("codeql-python", *(f"e2e-{i + 1}" for i in e2e),
            *(job for job in JOBS if not job.startswith("e2e-") and job != "codeql-python"))


class Preflight:
    def __init__(self, log_dir: Path, cache: Path, base: str, head: str):
        self.log_dir = log_dir
        self.cache = cache
        self.base = base
        self.head = head
        self.git_dir = git("rev-parse", "--path-format=absolute", "--git-common-dir")
        self.tag = f"preflight-{log_dir.name.rsplit('.', 1)[-1].lower()}"
        uid, gid = os.getuid(), os.getgid()
        toolchain = Path("scripts/preflight.Dockerfile").read_bytes()
        fingerprint = sha256(toolchain + f"{uid}:{gid}".encode()).hexdigest()[:12]
        self.tool_image = f"bifrost-preflight-tools:{fingerprint}"
        self.environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("BIFROST_", "COMPOSE_", "VITEST_"))
        }
        self.environment.update(BIFROST_TEST_IMAGE_TAG=self.tag, BIFROST_SKIP_BUILD="1",
                                BIFROST_CI_FIXTURES="1")
        self.active: set[subprocess.Popen] = set()
        self.lock = Lock()
        self.interrupted = False

    def run(self, command: list[str], directory: Path, log, *, low_priority=False,
            environment: dict[str, str] | None = None):
        if low_priority:
            command = ["nice", "-n", "8", *command]
        with self.lock:
            if self.interrupted:
                raise InterruptedError
            process = subprocess.Popen(command, cwd=directory,
                                       env=self.environment | (environment or {}), stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            self.active.add(process)
        try:
            if status := process.wait():
                raise subprocess.CalledProcessError(status, command)
        except KeyboardInterrupt:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            process.wait()
            raise
        finally:
            with self.lock:
                self.active.discard(process)

    def stop(self):
        self.interrupted = True
        with self.lock:
            for process in self.active:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)

    def tooling(self, directory: Path, command: list[str], log):
        self.run(["docker", "run", "--rm",
                  "--mount", f"type=bind,src={directory},dst={directory}",
                  "--mount", f"type=bind,src={self.git_dir},dst={self.git_dir},readonly",
                  "--mount", f"type=bind,src={self.cache},dst=/cache",
                  "--env", "PIP_CACHE_DIR=/cache/pip", "--env", "npm_config_cache=/cache/npm",
                  "--workdir", str(directory), self.tool_image, *command], directory, log)

    def prepare(self):
        root = Path.cwd()
        with (self.log_dir / "prepare.log").open("w") as log:
            self.run(["docker", "build", "--file", "api/Dockerfile.dev", "--tag",
                      f"bifrost-test-api-dev:{self.tag}", "."], root, log)
            self.run(["docker", "build", "--file", "scripts/preflight.Dockerfile",
                      "--build-arg", f"RUNNER_UID={os.getuid()}",
                      "--build-arg", f"RUNNER_GID={os.getgid()}",
                      "--tag", self.tool_image, "scripts"], root, log)
            self.run([CI, "advisories", self.base], root, log)

    def browser(self, directory: Path, log):
        self.tooling(directory, ["bash", "-ec", """
            python3 -m venv /tmp/product-updates-venv
            /tmp/product-updates-venv/bin/pip install --require-hashes -r requirements-product-updates.lock
            /tmp/product-updates-venv/bin/python -m scripts.prepare_product_updates_image --target "$1"
        """, "prepare-product-updates", self.head], log)
        version = subprocess.check_output(["scripts/compute-dev-version.sh"],
                                          cwd=directory, text=True).strip()
        for recipe, image, build_arg, context in (
            ("api/Dockerfile", "bifrost-test-api-candidate", f"BIFROST_VERSION={version}", "."),
            ("client/Dockerfile", "bifrost-test-client-e2e", f"VITE_BIFROST_VERSION={version}", "client"),
            ("client/Dockerfile.playwright", "bifrost-test-playwright", None, "client"),
        ):
            command = ["docker", "build", "--file", recipe, "--tag", f"{image}:{self.tag}"]
            if build_arg:
                command.extend(["--build-arg", build_arg])
            self.run([*command, context], directory, log, low_priority=True)
        self.run([CI, "api-candidate", f"bifrost-test-api-candidate:{self.tag}", version], directory, log)
        self.run([CI, "browser"], directory, log, environment={
            "BIFROST_PLAYWRIGHT_RESULTS_DIR": str(self.log_dir / "playwright-results"),
        })

    def job(self, job: str, directory: Path) -> bool:
        started = time.monotonic()
        path = self.log_dir / f"{job}.log"
        print(f"Starting {job} ({path})", flush=True)
        try:
            with path.open("w") as log:
                if job.startswith("e2e-"):
                    self.run([CI, "e2e-shard", job.removeprefix("e2e-"), "3"], directory, log)
                elif job.startswith("codeql-"):
                    self.run(["scripts/codeql-local.sh", "--lang", job.removeprefix("codeql-"),
                              "--base", self.base, "--fail-on-alerts",
                              "--sarif", str(path.with_suffix(".sarif"))], directory, log,
                             low_priority=True)
                elif job == "browser":
                    self.browser(directory, log)
                elif job in {"lint", "client-unit"}:
                    if job == "lint":
                        self.run([CI, "pins"], directory, log)
                    self.tooling(directory, [CI, job], log)
                else:
                    self.run([CI, job], directory, log)
        except subprocess.CalledProcessError:
            success = False
        else:
            success = True
        elapsed = time.monotonic() - started
        status = "PASS" if success else "FAIL"
        print(f"{status:4} {job:<28} {elapsed:7.1f}s  {path}", flush=True)
        return success

    def run_jobs(self, directories: dict[str, Path], limit: int) -> bool:
        pending = list(directories)
        active = {}
        passed = True
        pool = ThreadPoolExecutor(max_workers=limit)
        try:
            while pending or active:
                while len(active) < limit:
                    job = next_job(pending, list(active.values()))
                    if job is None:
                        break
                    pending.remove(job)
                    active[pool.submit(self.job, job, directories[job])] = job
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    del active[future]
                    passed = future.result() and passed
            return passed
        except BaseException:
            self.stop()
            raise
        finally:
            pool.shutdown(cancel_futures=True)

    def execute(self, scratch: Path, jobs: int) -> bool:
        directories = {}
        with (self.log_dir / "worktrees.log").open("w") as log:
            try:
                for job in job_order():
                    directory = scratch / job
                    self.run(["git", "worktree", "add", "--quiet", "--detach",
                              str(directory), self.head], Path.cwd(), log)
                    directories[job] = directory
                return self.run_jobs(directories, jobs)
            finally:
                if self.interrupted:
                    # Finish Compose cleanup while each job's checkout still exists.
                    for job, directory in directories.items():
                        if uses_stack(job):
                            status = subprocess.run(["./test.sh", "stack", "down"], cwd=directory,
                                                    env=self.environment, stdout=log,
                                                    stderr=subprocess.STDOUT).returncode
                            if status:
                                print(f"{job} stack cleanup exited {status}. See {log.name}.", flush=True)
                for directory in directories.values():
                    subprocess.run(["git", "worktree", "remove", "--force", directory],
                                   check=True, stdout=log, stderr=subprocess.STDOUT)


@contextmanager
def preflight_lock(cache: Path):
    with (cache / "preflight.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another local preflight is running on this host.") from exc
        yield


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=4,
                        help="Maximum concurrent jobs (default: 4, with at most 3 Docker test stacks)")
    args = parser.parse_args()
    cache = (Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
             / "bifrost" / "preflight").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    started = time.monotonic()
    log_dir = Path(tempfile.mkdtemp(prefix="bifrost-preflight."))
    print(f"Preflight logs: {log_dir}", flush=True)
    try:
        with preflight_lock(cache), tempfile.TemporaryDirectory(prefix="bifrost-preflight-src.") as worktrees:
            base, head = candidate()
            print(f"Candidate {head} against {base}", flush=True)
            run = Preflight(log_dir, cache, base, head)
            try:
                run.prepare()
                if not run.execute(Path(worktrees), args.jobs):
                    return 1
                if candidate() != (base, head):
                    raise ValueError("The branch or origin/main moved during preflight.")
            finally:
                run.stop()
                for image in ("bifrost-test-api-dev", "bifrost-test-api-candidate",
                              "bifrost-test-client-e2e", "bifrost-test-playwright"):
                    subprocess.run(["docker", "image", "rm", f"{image}:{run.tag}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except (ValueError, subprocess.CalledProcessError, KeyboardInterrupt) as exc:
        print(f"Preflight stopped. {exc or 'Interrupted.'} See {log_dir}.")
        return 1
    finally:
        print(f"Total wall time: {time.monotonic() - started:.1f}s. Logs: {log_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
