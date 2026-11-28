import json
import unittest
from unittest.mock import mock_open, patch

from scripts.dependency_advisories import packages, query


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
