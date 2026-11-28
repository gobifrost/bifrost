import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import mock_open, patch

from scripts.dependency_advisories import added_packages, packages, query


class DependencyAdvisoriesTests(unittest.TestCase):
    def test_npm_uses_resolved_names_for_aliases_and_nested_dependencies(self):
        content = json.dumps({"packages": {
            "": {"name": "root", "version": "1"},
            "node_modules/local": {"link": True},
            "node_modules/alias": {"name": "real-name", "version": "1.2.3"},
            "node_modules/alias/node_modules/@scope/child": {"version": "2.0"},
        }})
        self.assertEqual(packages("client/package-lock.json", content),
                         {("npm", "real-name", "1.2.3"), ("npm", "@scope/child", "2.0")})

    def test_python_normalizes_names_and_keeps_marker_specific_versions(self):
        pins = "# lock\nExample_Foo[extra]==1.0 ; python_version < '3.13' \\\n    --hash=sha256:deadbeef\nexample.foo==2.0\n"
        self.assertEqual(packages("requirements.lock", pins),
                         {("PyPI", "example-foo", "1.0"), ("PyPI", "example-foo", "2.0")})

    def test_query_retains_findings_from_later_pages(self):
        first = mock_open(read_data='{"results":[{"next_page_token":"next"}]}')()
        second = mock_open(read_data='{"results":[{"vulns":[{"id":"GHSA-test"}]}]}')()
        package = ("PyPI", "example", "1.0")
        with patch("scripts.dependency_advisories.urlopen", side_effect=[first, second]) as fetch:
            self.assertEqual(query([package]), {package: {"GHSA-test"}})
        self.assertEqual(json.loads(fetch.call_args.args[0].data)["queries"][0]["page_token"], "next")


    def test_git_comparison_checks_only_new_versions_in_the_changed_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / "client" / "package-lock.json"
            lock.parent.mkdir()
            lock.write_text('{"packages":{"node_modules/unchanged":{"version":"1"},'
                            '"node_modules/upgraded":{"version":"1"}}}')
            def commit(message):
                subprocess.run(["git", "-C", root, "add", "."], check=True)
                subprocess.run(["git", "-C", root, "-c", "user.name=Test",
                                "-c", "user.email=test@example.invalid", "commit", "-qm", message],
                               check=True)

            subprocess.run(["git", "-C", root, "init", "-q"], check=True)
            commit("base")
            lock.write_text('{"packages":{"node_modules/unchanged":{"version":"1"},'
                            '"node_modules/upgraded":{"version":"2"}}}')
            commit("candidate")

            original = Path.cwd()
            try:
                os.chdir(root)
                self.assertEqual(added_packages("HEAD^"),
                                 {("npm", "upgraded", "2"): ["client/package-lock.json"]})
            finally:
                os.chdir(original)
