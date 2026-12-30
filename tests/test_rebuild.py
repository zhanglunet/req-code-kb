"""Rebuilding a requirement keeps its harvest records and drops stale sharing.

    python3 tests/test_rebuild.py
"""

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.cli import main  # noqa: E402
from reqkb.harvest import harvest  # noqa: E402


class RebuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.kb = os.path.join(self.root, "kb")
        self.write("repo/alpha.py", "def alpha_entry():\n    return 1\n")
        self.write("repo/beta.py", "def beta_entry():\n    return 2\n")

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def build(self, req_id, text):
        req = self.write(f"{req_id}.md", text)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = main(["build", "--repo", os.path.join(self.root, "repo"),
                         "--req", req, "--kb", self.kb, "--level", "vibe",
                         "--yes"])
        self.assertEqual(code, 0)

    def page(self, req_id):
        with open(os.path.join(self.kb, "requirements", f"{req_id}.md"),
                  encoding="utf-8") as fh:
            return fh.read()

    def index(self):
        with open(os.path.join(self.kb, "index.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_rebuild_keeps_harvest_records(self):
        self.build("r1", "Change `alpha_entry`.\n")
        harvest(self.kb, "r1", ["alpha.py"], pr_ref="#1", date="2026-01-01")
        harvest(self.kb, "r1", ["beta.py"], pr_ref="#2", date="2026-01-02")
        records = self.page("r1").split("## 回流记录", 1)[1]

        self.build("r1", "Change `beta_entry`.\n")
        rebuilt = self.page("r1")
        self.assertIn("Change `beta_entry`.", rebuilt)
        self.assertNotIn("Change `alpha_entry`.", rebuilt)
        self.assertEqual(rebuilt.split("## 回流记录", 1)[1], records)
        self.build("r1", "Change `beta_entry`.\n")
        self.assertEqual(self.page("r1"), rebuilt)
        self.assertEqual(len(self.index()["r1"]["harvest"]), 2)

    def test_heading_quoted_in_requirement_is_not_a_record(self):
        text = "Change `alpha_entry`.\n\n## 回流记录\n\nquoted\n"
        self.build("r1", text)
        first = self.page("r1")
        self.build("r1", text)
        self.assertEqual(self.page("r1"), first)
        harvest(self.kb, "r1", ["alpha.py"], date="2026-01-01")
        self.build("r1", text)
        page = self.page("r1")
        self.assertEqual(page.count("\n\nquoted\n"), 1)
        self.assertEqual(page.count("2026-01-01"), 1)

    def test_shared_with_follows_current_files(self):
        self.build("r1", "Change `alpha_entry`.\n")
        self.build("r2", "Change `alpha_entry`.\n")
        self.assertEqual(self.index()["r1"]["shared_with"], ["r2"])
        self.assertEqual(self.index()["r2"]["shared_with"], ["r1"])
        self.build("r1", "Change `beta_entry`.\n")
        self.assertEqual(self.index()["r1"]["shared_with"], [])
        self.assertEqual(self.index()["r2"]["shared_with"], [])
        self.build("r1", "Change `alpha_entry`.\n")
        self.assertEqual(self.index()["r1"]["shared_with"], ["r2"])
        self.assertEqual(self.index()["r2"]["shared_with"], ["r1"])


if __name__ == "__main__":
    unittest.main()
