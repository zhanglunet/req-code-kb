"""Messy folders (temp files, archive copies, caches, binaries,
oversized files) must not flood the index or vanish silently."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reqkb.parse import MAX_CODE_BYTES, MAX_MD_BYTES, parse_repo

ORDERS = '''"""Order processing: validate, price and persist customer orders."""


def process_order(order):
    """Validate and persist one order, returning a receipt.

    The receipt carries the order id, the confirmed total and the
    status the customer sees on the confirmation page.
    """
    return {"id": order["id"], "status": "confirmed"}
'''
GUIDE = """# Order guide

## Processing orders

Call `process_order` with an order dict; it validates items and
returns a receipt with the confirmed total for the customer.
Receipts are what support quotes back when a customer asks about
an order, so keep the wording stable across releases.
"""


class MessyRepoTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.req = self.root / "request.md"
        self.req.write_text("订单处理：`process_order` 如何返回回执？\n",
                            encoding="utf-8")
        self.write("app/orders.py", ORDERS)
        self.write("docs/order-guide.md", GUIDE)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_bytes(self, rel, data):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def add_junk(self):
        # Office / Emacs lock files carrying a source extension.
        self.write("~$order-guide.md", "process_order " * 40)
        self.write("docs/.#order-guide.md", "process_order " * 40)
        # Cache / tool / build directories.
        for name in (".cache", ".idea", "target", "tmp", "__MACOSX"):
            self.write(f"{name}/cached.py",
                       "def process_order_cached(o):\n    return o\n")
            self.write(f"{name}/cached.md", "# cache\n\nprocess_order\n")
        # Extracted archive copies and renamed duplicates.
        self.write("archive/app/orders.py", ORDERS)
        self.write("archive (1)/docs/order-guide.md", GUIDE)
        self.write("copies/guide-copy-00.md", GUIDE)
        # Binaries masquerading as source files.
        self.write_bytes("data/blob.md", b"\x89PNG\r\n\x1a\n\x00" + b"x" * 4096)
        self.write_bytes("data/photo.py", b"\xff\xd8\xff\xe0\x00" + b"x" * 4096)
        # Oversized files.
        self.write("docs/huge.md", "# Huge\n\n" + "filler " * (MAX_MD_BYTES // 7))
        self.write("app/generated.py",
                   "ROW = 1\n" * (MAX_CODE_BYTES // 8 + 10))

    def build(self):
        kb = self.root / "kb"
        result = subprocess.run(
            [sys.executable, "-m", "reqkb", "build", "--repo", str(self.repo),
             "--req", str(self.req), "--kb", str(kb), "--yes"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, json.loads((kb / "index.json").read_text(encoding="utf-8"))

    def test_build_skips_junk_and_reports_it(self):
        self.add_junk()
        result, index = self.build()
        selected = index["request"]["files"]
        self.assertIn("app/orders.py", selected)
        for path in selected:
            self.assertFalse(
                path.startswith(("archive", "copies/", ".cache/", "target/",
                                 "tmp/", "__MACOSX/", "data/")),
                f"junk file selected: {path}",
            )
            self.assertNotIn("~$", path)
        # Nothing is dropped silently: every reason is reported.
        self.assertIn("临时/锁文件 2 个", result.stderr)
        self.assertIn("二进制文件 2 个", result.stderr)
        self.assertIn("超大文件 2 个", result.stderr)
        self.assertIn("内容重复 3 个", result.stderr)
        self.assertIn("已跳过缓存/构建/临时目录", result.stderr)
        for name in (".cache", ".idea", "target", "tmp", "__MACOSX"):
            self.assertIn(name, result.stderr)

    def test_parse_repo_counts_and_keeps_shallowest_duplicate(self):
        self.add_junk()
        skipped, skipped_dirs = {}, {}
        files = parse_repo(str(self.repo), skipped=skipped,
                           skipped_dirs=skipped_dirs)
        self.assertEqual(set(files), {"app/orders.py", "docs/order-guide.md"})
        self.assertEqual(skipped, {"temp": 2, "binary": 2,
                                   "oversized": 2, "duplicate": 3})
        self.assertEqual(
            skipped_dirs,
            {".cache": 1, ".idea": 1, "target": 1, "tmp": 1, "__MACOSX": 1},
        )

    def test_clean_repo_reports_no_skips(self):
        result, index = self.build()
        self.assertIn("app/orders.py", index["request"]["files"])
        self.assertNotIn("提示：已跳过", result.stderr)

    def test_one_overly_complex_python_file_does_not_stop_the_build(self):
        sources = {
            # Valid code, but the tree is too deep to walk.
            "gen/terms.py": "def early():\n    pass\n\nx = " + " + ".join(["'s'"] * 3000),
            "gen/chain.py": "x = q" + ".f(1)" * 3000,
            # The parser itself gives up on this one.
            "gen/unary.py": "x = " + "-" * 20000 + "1\n",
            # Past the binary check; some Pythons raise ValueError here.
            "gen/late_nul.py": "# pad\n" * 2000 + "\0\n",
        }
        for rel, text in sources.items():
            self.write(rel, text)
        result, index = self.build()
        self.assertIn("app/orders.py", index["request"]["files"])
        self.assertIn("只按文本索引", result.stderr)
        for rel in ("gen/terms.py", "gen/chain.py", "gen/unary.py"):
            self.assertIn(rel, result.stderr)
        files = parse_repo(str(self.repo))
        self.assertLessEqual(set(sources), set(files))
        self.assertEqual(files["gen/terms.py"].symbols, {})
        self.assertIn("process_order", files["app/orders.py"].symbols)


if __name__ == "__main__":
    unittest.main()
