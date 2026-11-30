"""Tests for the local CodeQL PR line filter."""

import unittest

from scripts.codeql_changed_lines import changed_lines, findings


class ChangedLinesTests(unittest.TestCase):
    def test_tracks_additions_and_skips_deletions(self) -> None:
        diff = """diff --git a/api/first.py b/api/first.py
--- a/api/first.py
+++ b/api/first.py
@@ -4,0 +5,2 @@
+one
+two
@@ -20,1 +22,0 @@
-gone
diff --git a/api/second.py b/api/second.py
--- /dev/null
+++ b/api/second.py
@@ -0,0 +1,3 @@
+a
+b
+c
"""

        self.assertEqual(changed_lines(diff), {
            "api/first.py": [[5, 6]],
            "api/second.py": [[1, 3]],
        })


    def test_finding_overlaps_changed_lines_and_matches_relative_path(self):
        def result(path, start, end):
            return {"ruleId": "example", "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": path},
                "region": {"startLine": start, "endLine": end},
            }}]}

        sarif = {"runs": [{"results": [
            result("./api/old.py", 1, 8),
            result("api/name%20with%20spaces.py", 2, 6),
            result("api/name%20with%20spaces.py", 11, 12),
        ]}]}
        ranges = {"api/name with spaces.py": [[5, 8]]}
        self.assertEqual(list(findings(sarif, ranges, "")),
                         [("example", "api/name with spaces.py", 2)])
