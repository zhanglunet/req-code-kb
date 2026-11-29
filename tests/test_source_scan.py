"""Local builds tolerate source entries whose targets are missing."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reqkb.parse import iter_source_files, parse_repo


class SourceScanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.req = self.root / "request.md"
        self.req.write_text("Trace `recover_receipts` and the receipt guide.\n",
                            encoding="utf-8")
        (self.repo / "guide.md").write_text(
            "## Receipt guide\n\nUse `recover_receipts` for retries.\n",
            encoding="utf-8",
        )

    def build(self):
        kb = self.root / "kb"
        result = subprocess.run(
            [sys.executable, "-m", "reqkb", "build", "--repo", str(self.repo),
             "--req", str(self.req), "--kb", str(kb), "--yes"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, json.loads((kb / "index.json").read_text(encoding="utf-8"))

    def test_build_skips_dangling_links_and_reads_valid_file_links(self):
        target = self.root / "worker.py"
        target.write_text("def recover_receipts():\n    return []\n", encoding="utf-8")
        try:
            (self.repo / "worker.py").symlink_to(target)
            for name in ("archived.md", "archived.py", "archived.sql"):
                (self.repo / name).symlink_to(f"missing-{name}")
        except (NotImplementedError, PermissionError):
            self.skipTest("file symlinks unavailable")

        result, index = self.build()
        self.assertEqual(set(index["request"]["files"]), {"guide.md", "worker.py"})
        self.assertNotIn("sql: 1", result.stderr)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes unavailable")
    def test_build_does_not_open_a_named_pipe(self):
        os.mkfifo(self.repo / "archived.py")
        _, index = self.build()
        self.assertEqual(index["request"]["files"], ["guide.md"])

    def test_build_skips_unresolvable_file_links(self):
        (self.repo / "former-directory").touch()
        cases = {
            "loop.js": "loop.js",
            "archived.md": "former-directory/guide.md",
        }
        for name, target in cases.items():
            with self.subTest(name=name):
                link = self.repo / name
                try:
                    link.symlink_to(target)
                except (NotImplementedError, PermissionError):
                    self.skipTest("file symlinks unavailable")
                try:
                    result, index = self.build()
                    self.assertEqual(index["request"]["files"], ["guide.md"])
                    self.assertNotIn("javascript: 1", result.stderr)
                finally:
                    link.unlink()

    @unittest.skipUnless(os.name == "posix" and os.getuid() != 0,
                         "requires POSIX directory permissions")
    def test_unreadable_target_does_not_block_disabled_language(self):
        protected = self.root / "protected"
        protected.mkdir()
        target = protected / "target.js"
        target.touch()
        (self.repo / "unavailable.js").symlink_to(target)
        protected.chmod(0)
        try:
            result, index = self.build()
            self.assertEqual(index["request"]["files"], ["guide.md"])
            self.assertIn("javascript: 1", result.stderr)
            (self.repo / "blocked.md").symlink_to(target)
            with self.assertRaises(PermissionError):
                parse_repo(str(self.repo))
        finally:
            protected.chmod(0o700)

    def test_source_deleted_after_scan_does_not_abort_parse(self):
        vanished = self.repo / "vanishing.md"
        vanished.write_text("Vanishing file.\n", encoding="utf-8")

        def scan_then_delete(root, **kwargs):
            entries = iter_source_files(root, **kwargs)
            vanished.unlink()
            return entries

        with patch("reqkb.parse.iter_source_files", side_effect=scan_then_delete):
            files = parse_repo(str(self.repo))
        self.assertEqual(list(files), ["guide.md"])


if __name__ == "__main__":
    unittest.main()
