"""Run the real mirror sync against a small skill tree."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parent / "sync-codex-skills.sh"
TARGET = "../.claude/skills/bifrost-build"


class SyncCodexSkillsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="bifrost-skill-sync-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ("scripts", "skills", "plugins/bifrost/skills/retired", ".codex/skills"):
            (self.root / name).mkdir(parents=True)
        shutil.copyfile(SCRIPT, self.root / "scripts" / SCRIPT.name)
        for skill in ("bifrost-build", "bifrost-release"):
            source = self.root / ".claude/skills" / skill
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text(skill)

    def assert_synced(self):
        subprocess.run(
            ["bash", str(self.root / "scripts" / SCRIPT.name)], check=True, capture_output=True,
        )
        for mirror, skill in (
            ("plugins/bifrost/skills", "bifrost-build"), (".codex/skills", "bifrost-release"),
        ):
            self.assertEqual([p.name for p in (self.root / mirror).iterdir()], [skill])
            self.assertEqual((self.root / mirror / skill / "SKILL.md").read_text(), skill)

    def test_symlinked_public_skill(self):
        (self.root / "skills/build").symlink_to(TARGET)
        self.assert_synced()

    def test_public_skill_checked_out_without_symlink_support(self):
        # With core.symlinks=false git writes the link target into a plain file.
        # The sync must not read that as "no public skills" and delete the mirror.
        (self.root / "skills/build").write_text(TARGET)
        self.assert_synced()

    def test_failed_or_incomplete_copy_preserves_existing_public_mirror(self):
        (self.root / "skills/build").write_text(TARGET)
        prior = self.root / "plugins/bifrost/skills/bifrost-build"
        prior.mkdir()
        (prior / "SKILL.md").write_text("previous public mirror")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        copy = bin_dir / "cp"
        for status in (1, 0):
            with self.subTest(copy_exit_status=status):
                copy.write_text(
                    f'#!/bin/sh\nmkdir "$3"\necho partial > "$3/SKILL.md"\nexit {status}\n'
                )
                copy.chmod(0o755)
                result = subprocess.run(
                    ["bash", str(self.root / "scripts" / SCRIPT.name)],
                    env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
                    capture_output=True,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((prior / "SKILL.md").read_text(), "previous public mirror")
                self.assertEqual(list(prior.parent.glob(".skill-sync.*")), [])



if __name__ == "__main__":
    unittest.main()
