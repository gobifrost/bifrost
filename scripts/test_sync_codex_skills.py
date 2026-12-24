"""Run the real mirror sync against a small skill tree."""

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


if __name__ == "__main__":
    unittest.main()
