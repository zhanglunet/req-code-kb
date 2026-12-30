"""The agent skills: each stands on its own, and says what reqkb really does."""

import json
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "reqkb"
sys.path.insert(0, str(ROOT / "tools"))

import package_skills
import skill_docs

SKILLS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))
REPO_URL = "https://github.com/zhanglunet/req-code-kb"


def frontmatter(path):
    head = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.S)[1]
    return dict(line.split(": ", 1) for line in head.splitlines())


class Skills(unittest.TestCase):
    def test_names_and_descriptions(self):
        self.assertEqual([p.parent.name for p in SKILLS],
                         ["reqkb-chain", "reqkb-impact", "reqkb-ontology", "reqkb-setup"])
        for path in SKILLS:
            with self.subTest(skill=path.parent.name):
                head = frontmatter(path)
                self.assertEqual(set(head), {"name", "description"})
                self.assertEqual(head["name"], path.parent.name)
                self.assertLessEqual(len(head["description"]), 1024)  # limit of the format
                # Unquoted YAML: either would end the value or start a comment.
                self.assertNotRegex(head["description"], r": | #")

    def test_links_stay_inside_the_skill(self):
        for path in (PLUGIN / "skills").rglob("*.md"):
            for link in re.findall(r"\]\(([^)\s]+)\)", path.read_text(encoding="utf-8")):
                with self.subTest(file=path.name, link=link):
                    if link.startswith(f"{REPO_URL}/blob/main/"):
                        target = ROOT / link.removeprefix(f"{REPO_URL}/blob/main/").partition("#")[0]
                    else:
                        target = (path.parent / link).resolve()
                        self.assertIn(path.relative_to(PLUGIN / "skills").parts[0], target.parts)
                    self.assertTrue(target.is_file())

    def test_copies_match_the_guide(self):
        for path, title in skill_docs.COPIES.items():
            with self.subTest(file=path.name):
                self.assertEqual(path.read_text(encoding="utf-8"), skill_docs.section(title),
                                 "run: python tools/skill_docs.py")

    def test_options_exist(self):
        for command in ("impact", "chain", "flow", "explain", "trace", "ontology", "confirm"):
            usage = subprocess.run([sys.executable, "-m", "reqkb", command, "--help"], cwd=ROOT,
                                   check=True, capture_output=True, text=True, encoding="utf-8").stdout
            for path in SKILLS:
                for line in re.findall(rf"reqkb {command}\b[^`\n]*", path.read_text(encoding="utf-8")):
                    for word in shlex.split(line, comments=True):
                        if word.startswith("--"):
                            with self.subTest(skill=path.parent.name, line=line):
                                self.assertIn(word, usage)

    def test_plugin_manifests(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        entry, = market["plugins"]
        self.assertEqual(entry["name"], plugin["name"])
        self.assertEqual((ROOT / entry["source"]).resolve(), PLUGIN)
        # Without a version each commit counts as a new one, so an update brings changes.
        self.assertNotIn("version", plugin)
        guide = (ROOT / "docs" / "skills.md").read_text(encoding="utf-8")
        self.assertIn(f"/plugin install {plugin['name']}@{market['name']}\n", guide)

    def test_other_tools_have_the_same_plugin(self):
        def read(path):
            return json.loads((ROOT / path).read_text(encoding="utf-8"))

        claude = read("plugins/reqkb/.claude-plugin/plugin.json")
        for tool in ("cursor", "codex"):
            with self.subTest(tool=tool):
                plugin = read(f"plugins/reqkb/.{tool}-plugin/plugin.json")
                self.assertEqual({key: plugin.get(key) for key in claude}, claude)
                self.assertNotIn("version", plugin)
                self.assertEqual((PLUGIN / plugin["skills"]).resolve(), PLUGIN / "skills")
        cursor, = read(".cursor-plugin/marketplace.json")["plugins"]
        codex, = read(".agents/plugins/marketplace.json")["plugins"]
        self.assertEqual({cursor["name"], codex["name"]}, {claude["name"]})
        for source in (cursor["source"], codex["source"]["path"]):
            self.assertEqual((ROOT / source).resolve(), PLUGIN)

    def test_archives_for_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = package_skills.pack(Path(tmp))
            self.assertEqual([p.stem for p in made], [p.parent.name for p in SKILLS])
            for path in made:
                with zipfile.ZipFile(path) as archive:
                    names = set(archive.namelist())
                self.assertIn(f"{path.stem}/SKILL.md", names)
                self.assertEqual({name.split("/")[0] for name in names}, {path.stem})


if __name__ == "__main__":
    unittest.main()
