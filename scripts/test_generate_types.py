"""Regression test for selecting the schema URL in the type-generation wrapper."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]


class GenerateTypesTest(unittest.TestCase):
    def test_readiness_and_generation_use_the_same_schema_url(self):
        cases = (
            ({}, "http://localhost:8000/openapi.json"),
            (
                {"API_URL": "http://localhost:43210/"},
                "http://localhost:43210/openapi.json",
            ),
            (
                {
                    "API_URL": "http://localhost:43210",
                    "OPENAPI_URL": "http://localhost:43211/schema",
                },
                "http://localhost:43211/schema",
            ),
        )
        with TemporaryDirectory() as directory:
            test_bin = Path(directory)
            curl = test_bin / "curl"
            curl_log = test_bin / "curl-url"
            curl.write_text(
                '#!/bin/bash\nprintf "%s\\n" "${@: -1}" > "$BIFROST_TEST_CURL_LOG"\n'
            )
            npm = test_bin / "npm"
            npm.write_text(
                '#!/bin/bash\n'
                'test "$*" = "run generate:types" || exit 1\n'
                'printf "generated %s\\n" "$OPENAPI_URL"\n'
            )
            curl.chmod(0o755)
            npm.chmod(0o755)
            env = os.environ.copy()
            env.pop("API_URL", None)
            env.pop("OPENAPI_URL", None)
            env["PATH"] = f"{test_bin}{os.pathsep}{env['PATH']}"
            env["BIFROST_TEST_CURL_LOG"] = str(curl_log)

            for overrides, url in cases:
                with self.subTest(overrides=overrides):
                    result = subprocess.run(
                        ["./scripts/generate-types.sh"],
                        cwd=ROOT,
                        env=env | overrides,
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=10,
                    )
                    self.assertEqual(curl_log.read_text().strip(), url)
                    self.assertIn(f"generated {url}", result.stdout.splitlines())
