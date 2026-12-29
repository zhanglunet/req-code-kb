"""The npm package: what it installs, replaces and removes, as npm packs it."""

import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAMES = ["reqkb-chain", "reqkb-impact", "reqkb-ontology", "reqkb-setup"]
# Stands in for uv: notes what it was asked, and "installs" a command.
UV = """#!/bin/sh
echo "$@" >> "$HOME/uv.log"
[ "$1" = tool ] || exit 0
[ "$NO_PARSERS" = 1 ] && [ "$3" = "reqkb[languages]" ] && exit 1
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\\necho "python reqkb: $*"\\nexit 2\\n' > "$HOME/.local/bin/reqkb"
chmod +x "$HOME/.local/bin/reqkb"
"""


@unittest.skipUnless(shutil.which("npm") and os.name == "posix", "needs npm, and sh for the stand-in")
class Npm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        subprocess.run(["npm", "pack", "--pack-destination", cls.shared.name], cwd=ROOT / "npm",
                       check=True, capture_output=True)
        cls.archive, = Path(cls.shared.name).glob("*.tgz")
        with tarfile.open(cls.archive) as archive:
            archive.extractall(cls.shared.name)
        cls.package = Path(cls.shared.name, "package")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name, "home")
        self.skills = self.home / ".claude" / "skills"
        self.bin = Path(tmp.name, "bin")
        self.home.mkdir()
        self.bin.mkdir()
        for name in ("node", "sh", "mkdir", "chmod"):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "uv").write_text(UV)
        (self.bin / "uv").chmod(0o755)

    def run_it(self, *args, code=0, **env):
        done = subprocess.run(["node", str(self.package / "bin" / "reqkb.js"), *args], cwd=self.home,
                              env={"HOME": str(self.home), "PATH": str(self.bin), **env},
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def test_package_holds_the_skills(self):
        for path in (ROOT / "plugins" / "reqkb" / "skills").rglob("*.md"):
            copy = self.package / path.relative_to(ROOT / "plugins" / "reqkb")
            self.assertEqual(copy.read_bytes(), path.read_bytes())
        self.assertTrue((self.package / "LICENSE").is_file())

    def test_install_run_and_uninstall(self):
        self.run_it("impact", "x", code=1)  # nothing to run yet
        self.run_it("install")
        self.assertEqual(sorted(p.name for p in self.skills.glob("reqkb-*")), NAMES)
        self.assertIn("tool install reqkb[languages]", (self.home / "uv.log").read_text())
        self.assertIn("python reqkb: impact a b", self.run_it("impact", "a b", code=2))
        # Again: it brings the skills up to date and leaves the command alone.
        (self.skills / "reqkb-impact" / "SKILL.md").write_text("old")
        self.assertIn("已经有了", self.run_it("install"))
        self.assertNotEqual((self.skills / "reqkb-impact" / "SKILL.md").read_text(encoding="utf-8"), "old")
        self.assertEqual((self.home / "uv.log").read_text().count("tool install"), 1)
        self.run_it("uninstall")
        self.assertEqual(list(self.skills.iterdir()), [])

    def test_keeps_what_it_did_not_install(self):
        mine = self.skills / "reqkb-impact" / "SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine")
        self.assertIn("跳过技能 reqkb-impact", self.run_it("install", "--skills-only"))
        self.run_it("uninstall")
        self.assertEqual(mine.read_text(), "mine")
        self.assertFalse((self.home / "uv.log").exists())
        self.run_it("install", "--skills-only", "--force")
        self.assertNotEqual(mine.read_text(encoding="utf-8"), "mine")

    def test_removes_only_its_own_names(self):
        self.run_it("install", "--skills-only")
        keep = self.home / "keep"
        keep.mkdir()
        (self.skills / ".reqkb-manifest.json").write_text(json.dumps({"skills": ["../../keep", "reqkb-chain"]}))
        self.run_it("uninstall")
        self.assertTrue(keep.is_dir())
        self.assertFalse((self.skills / "reqkb-chain").exists())

    def test_project_target_and_preview(self):
        project = self.home / "work"
        project.mkdir()
        self.run_it("install", "--target", "codex", "--project", str(project), "--dry-run")
        self.assertEqual(list(project.iterdir()), [])
        self.run_it("install", "--target", "codex", "--project", str(project))
        self.assertTrue((project / ".agents" / "skills" / "reqkb-chain" / "SKILL.md").is_file())
        self.assertFalse(self.skills.exists())
        self.run_it("install", "--target", "constructor", code=1)
        self.run_it("install", "--project", str(self.home / "none"), code=1)

    def test_without_parsers_for_this_machine(self):
        self.run_it("install", NO_PARSERS="1")
        self.assertIn("tool install reqkb\n", (self.home / "uv.log").read_text())

    def test_nothing_to_install_the_command_with(self):
        (self.bin / "uv").unlink()
        self.assertIn("astral.sh/uv", self.run_it("install", code=1))
        self.assertTrue((self.skills / "reqkb-chain").is_dir())


if __name__ == "__main__":
    unittest.main()
