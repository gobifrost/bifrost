"""Exercise portable job dispatch without starting Docker."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from scripts.pr_preflight import JOBS, job_order, next_job, preflight_lock

ROOT = Path(__file__).resolve().parent.parent


class PreflightTests(unittest.TestCase):
    def test_job_order_covers_every_portable_lane_once(self):
        self.assertCountEqual(job_order(), JOBS)
        self.assertEqual(job_order()[0], "codeql-python")

    def test_busy_test_stacks_leave_a_slot_for_non_stack_work(self):
        active = ["e2e-1", "e2e-2", "e2e-3"]
        pending = ["unit", "lint", "browser"]
        self.assertEqual(next_job(pending, active), "lint")
        self.assertEqual(next_job(pending, active[:2]), "unit")
        self.assertIsNone(next_job(["unit", "browser"], active))

    def test_portable_toolchain_versions_match_hosted_lint(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        lint_job = workflow.split("\n  lint:", 1)[1].split("\n  test-client-unit:", 1)[0]
        dockerfile = (ROOT / "scripts/preflight.Dockerfile").read_text()
        for language in ("python", "node"):
            version = re.search(rf'{language}-version: "(\d+\.\d+\.\d+)"', lint_job)
            self.assertIsNotNone(version)
            self.assertIn(f"FROM {language}:{version.group(1)}-bookworm", dockerfile)

    def test_local_lock_excludes_another_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            with preflight_lock(cache):
                with self.assertRaisesRegex(ValueError, "Another local preflight"):
                    with preflight_lock(cache):
                        self.fail("Second preflight acquired the lock")
            with preflight_lock(cache):
                pass

    def test_shared_ci_browser_selects_the_supplied_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            shutil.copyfile(ROOT / "scripts/ci-check.sh", root / "scripts/ci-check.sh")
            (root / "test.sh").write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$BIFROST_TEST_USE_CLIENT_IMAGE" "$BIFROST_CI_FIXTURES" "$@"\n'
            )
            (root / "test.sh").chmod(0o755)
            result = subprocess.check_output(["bash", "scripts/ci-check.sh", "browser"], cwd=root,
                                             text=True, env=dict(os.environ))
            self.assertEqual(result.splitlines(), ["1", "1", "client", "smoke"])

    def test_api_candidate_runs_the_supplied_digest_and_checks_its_version(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory)
            docker = fake_bin / "docker"
            docker.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
            docker.chmod(0o755)
            environment = dict(os.environ, PATH=f"{fake_bin}:{os.environ['PATH']}")
            image = "registry.example/bifrost@sha256:123"
            command = ["bash", "scripts/ci-check.sh", "api-candidate", image, "2.0.1"]
            result = subprocess.check_output(command, cwd=ROOT, text=True, env=environment)
            args = result.splitlines()
            self.assertEqual(args[:8], ["run", "--rm", "--env", "EXPECTED_VERSION=2.0.1",
                                        "--entrypoint", "python", image, "-c"])
            self.assertIn("from src.main import app", args[8])
            self.assertIn("get_version() == os.environ['EXPECTED_VERSION']", args[8])

    def test_browser_image_selection_keeps_normal_local_builds(self):
        source = (ROOT / "test.sh").read_text()
        start = source.split("start_test_client() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('BIFROST_TEST_USE_CLIENT_IMAGE:-0', start)
        self.assertIn('docker image inspect "bifrost-test-client-e2e:$BIFROST_TEST_IMAGE_TAG"', start)
        self.assertIn('docker compose -f "$COMPOSE_FILE" build client', start)
