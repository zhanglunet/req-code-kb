"""Finding definitions by intent: words, ranking, summary and gaps."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from find_bench import changed_lines
from test_atoms import commit, git, write

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.capabilities import render, search
from reqkb.cli import main
from reqkb.results import import_results
from reqkb.treesitter import OptionalLanguageError
from reqkb.words import is_test_path, pack, unpack

FILES = {
    "app/core.py": '''\
from typing import overload


class Report:
    """A list of rows to be printed."""

    def add(self, row):
        self.rows.append(row)

    def export_pdf(self, target):
        """Save the pages as a PDF document.

        Not shown: second paragraph.
        """
        return _render(target)


def _render(target):
    return target


@overload
def shrink(image: str): ...


def shrink(image):
    """缩小图片尺寸。"""
    return image


if limit:
    def compress(data): return data
else:
    def compress(data): return None


def rotate(image):
    limit = "thumbnail"
    return image
''',
    "app/other.py": "def shrink(cloth):\n    return cloth\n",
    "app/ranks.py": '''\
def gamma():
    return 1


def in_docstring():
    """Gamma, then gamma."""
    return 1


def in_code():
    return zeta(gamma, gamma, gamma)
''',
    "app/cli.py": '''\
import click
from .core import Report


@click.command("publish")
@click.option("--out")
def save_everything(out):
    """Write the report."""
    Report().export_pdf(out)
''',
    "tests/test_core.py": '''\
import click
from app.core import Report, _render, compress


@click.command("only-in-test")
def fake():
    Report().export_pdf("x")


def test_pdf():
    Report().export_pdf("x")


def test_both_ways():
    _render("x")
    Report().export_pdf("x")


def test_either():
    compress("x")


def test_through_the_command():
    from app.cli import save_everything
    save_everything()
''',
    "docs/use.md": "# Exporting\n\nCall `Report.export_pdf` or `shrink`.\n",
    "schema.sql": "CREATE TABLE invoices (id INT, customer TEXT);\n",
}


class FindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.tmp.name, "repo")
        cls.repo.mkdir()
        cls.db = str(Path(cls.tmp.name, "atoms.db"))
        git(cls.repo, "init", "-q")
        write(cls.repo, FILES)
        commit(cls.repo)
        build_snapshot(cls.repo, cls.db)
        report = Path(cls.tmp.name, "junit.xml")
        report.write_text('<testsuite><testcase classname="tests.test_core" name="test_pdf"/>'
                          '<testcase classname="tests.test_core" name="test_either"/>'
                          "</testsuite>", encoding="utf-8")
        import_results(cls.db, str(report), commit=git(cls.repo, "rev-parse", "HEAD"))
        cls.snapshot = Snapshot(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.snapshot.__exit__()
        cls.tmp.cleanup()

    def find(self, question, **options):
        return search(self.snapshot, question, **options)

    def names(self, question):
        return [item["qualname"] for item in self.find(question)["found"]]

    def test_docstring_name_and_code_words(self):
        self.assertEqual(self.names("save pages as pdf")[0], "Report.export_pdf")
        self.assertEqual(self.names("缩小图片")[0], "shrink")
        self.assertEqual(self.names("thumbnail"), ["rotate"])

    def test_name_then_docstring_then_code(self):
        self.assertEqual(self.names("gamma"), ["gamma", "in_docstring", "in_code"])

    def test_parts_of_one_class_are_one_result(self):
        found = self.find("report rows pdf")["found"]
        self.assertEqual(sum(f["qualname"].startswith("Report") for f in found), 1)
        report = next(f for f in found if f["qualname"].startswith("Report"))
        self.assertTrue(report["others"])

    def test_a_name_written_as_code_comes_first(self):
        for question in ("`shrink` image", "shrink(image) fails"):
            self.assertEqual(self.names(question)[0], "shrink")
        self.assertEqual(self.names("Report.export_pdf")[0], "Report.export_pdf")
        self.assertEqual(self.names("rotate pdf pages")[0], "Report.export_pdf")
        self.assertEqual(self.names("`rotate` pdf pages")[0], "rotate")

    def test_what_is_told_about_a_result(self):
        item = self.find("export pdf")["found"][0]
        self.assertEqual((item["path"], item["start_line"], item["end_line"]),
                         ("app/core.py", 10, 15))
        self.assertEqual(item["summary"], "Save the pages as a PDF document.")
        self.assertEqual([e["name"] for e in item["entries"]], ["publish"])
        self.assertEqual((item["tests"], item["indirect_tests"], item["outcomes"]),
                         (2, 1, {"passed": 1}))
        helper = next(f for f in self.find("render")["found"] if f["qualname"] == "_render")
        self.assertEqual((helper["tests"], helper["indirect_tests"]), (1, 2))
        self.assertEqual(len(item["documents"]), 1)
        self.assertEqual(item["namesakes"], 0)

    def test_gaps_are_told(self):
        text = render(self.find("thumbnail zeppelin"))
        for part in ("索引里没有的词：zeppelin", "匹配的词：thumbnail（1/2）",
                     "命令入口：没找到", "测试：没找到", "文档：没找到"):
            self.assertIn(part, text)
        self.assertIn("另有 1 个同名定义", render(self.find("缩小图片")))

    def test_tests_that_may_use_a_namesake_are_told_apart(self):
        found = self.find("compress")["found"]
        self.assertEqual([(f["tests"], f["unsure_tests"], f["outcomes"]) for f in found],
                         [(0, 1, {})])
        text = render(self.find("compress"))
        self.assertIn("1 个用到同名定义之一，不确定是不是它", text)
        self.assertNotIn("直接用到", text)

    def test_tables_of_one_schema_are_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp, "repo")
            repo.mkdir()
            git(repo, "init", "-q")
            write(repo, {"s.sql": "".join(
                f"CREATE TABLE {name} (customer INT);\n"
                for name in ("sales.a", "sales.b", "sales.c", "sales.d", "old.d"))})
            commit(repo)
            try:
                build_snapshot(repo, str(Path(tmp, "a.db")), languages=["sql"])
            except OptionalLanguageError as error:
                self.skipTest(str(error))
            with Snapshot(str(Path(tmp, "a.db"))) as snapshot:
                found = search(snapshot, "customer")["found"]
                self.assertEqual({f["qualname"] for f in found},
                                 {"sales.a", "sales.b", "sales.c", "sales.d", "old.d"})
                self.assertEqual({f["namesakes"] for f in found}, {0})

    def test_commands_are_found_by_name_with_their_function(self):
        found = self.find("publish")["found"]
        self.assertEqual([f["qualname"] for f in found], ["save_everything"])
        self.assertEqual([e["name"] for e in found[0]["entries"]], ["publish"])

    def test_tests_and_overloads_are_not_results(self):
        self.assertEqual(self.names("fake only-in-test"), [])
        starts = [f["start_line"] for f in self.find("shrink")["found"] if f["path"] == "app/core.py"]
        self.assertEqual(starts, [26])

    def test_ids_lead_to_evidence(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["evidence", "--db", self.db, "--q",
                         self.find("save pdf pages")["found"][0]["id"]])
        self.assertEqual(code, 0)
        self.assertIn("test_pdf", out.getvalue())

    def test_command_line(self):
        for question, code, part in (("export pdf", 0, "1. def export_pdf"),
                                     ("zeppelin", 2, "请换成"),):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["find", "--db", self.db, "--q", question]), code)
            self.assertIn(part, out.getvalue())

    def test_limits(self):
        self.assertEqual(len(self.find("image report", limit=1)["found"]), 1)
        self.assertGreater(self.find("image report", limit=1)["total"], 1)
        for question, limit in (("pdf", 0), ("pdf", 21), ("the of", 5), ("?!", 5)):
            with self.assertRaises(SnapshotError):
                self.find(question, limit=limit)

    def test_same_commit_gives_the_same_answer(self):
        again = str(Path(self.tmp.name, "again.db"))
        build_snapshot(self.repo, again)
        with Snapshot(again) as other:
            first, second = (search(s, "image report pdf")["found"] for s in (self.snapshot, other))
        self.assertEqual([f["id"] for f in first], [f["id"] for f in second])

    def test_a_repository_without_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp, "repo")
            repo.mkdir()
            git(repo, "init", "-q")
            write(repo, {"README.md": "# Pages\n"})
            commit(repo)
            build_snapshot(repo, Path(tmp, "a.db"))
            with Snapshot(Path(tmp, "a.db")) as snapshot:
                self.assertEqual(search(snapshot, "pages")["found"], [])


class PartsTest(unittest.TestCase):
    def test_test_paths(self):
        for path in ("tests/a.py", "x/__tests__/a.js", "conftest.py", "a/test_b.py", "a/b_test.go",
                     "src/a.test.js"):
            self.assertTrue(is_test_path(path), path)
        for path in ("django/test/client.py", "a/testing.py", "a/latest.py"):
            self.assertFalse(is_test_path(path), path)

    def test_packed_weights(self):
        self.assertEqual(list(unpack(pack([(1, 30), (70000, 99999)]))), [(1, 30), (70000, 65535)])

    def test_changed_lines(self):
        patch = ("--- a/m.py\n+++ b/m.py\n@@ -3,3 +3,3 @@\n a\n-b\n+c\n d\n"
                 "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x\n")
        self.assertEqual(changed_lines(patch), [("m.py", 4), ("m.py", 4)])


if __name__ == "__main__":
    unittest.main(verbosity=1)
