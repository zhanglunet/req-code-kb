"""Verification status, reviews and the queue of things to check."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_atoms import commit, git, write

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.cli import main
from reqkb.pending import collect, render, reviewable
from reqkb.results import import_results
from reqkb.verify import Reviews, Verifier, record

FILES = {
    "src/app/__init__.py": "from .core import Store, passes\nVERSION = '1'\n",
    "src/app/core.py": '''\
import abc
from typing import Generic, TypeVar

import click

T = TypeVar("T")


def passes(): pass
def fails(): pass
def skipped(): pass
def unrun(): pass
def untested(): pass
def named_only(): pass
def wraps(function): return function


class Base:
    def inherited(self): pass


class Store(Base):
    limit = 3

    def __init__(self):
        self.size = 0

    def load(self): pass
    def save_all(self): pass

    @property
    def path(self): pass


class Full:
    def one(self): pass
    def _hidden(self): pass


class Foreign(click.Command):
    def own(self): pass


class Plain(abc.ABC, Generic[T]):
    def go(self): pass


class Half:
    @staticmethod
    def bad(): fails()
    def good(self): pass


class Loose:
    def __getattr__(self, name): pass


@click.command("publish")
@click.option("--out")
def publish_it(out): pass


@click.command("lonely")
def lonely(): pass
''',
    "tests/test_core.py": '''\
from click.testing import CliRunner
from app.core import (Full, Half, Store, fails, lonely, named_only, passes, publish_it, skipped, unrun, wraps)


def test_passes(): passes()
def test_fails(): fails(); passes_too = Full
def test_skipped(): skipped()
def test_unrun(): unrun()
def test_named(): print(named_only)
def test_path(): Store().path
def test_load(): Store().load()
def test_full(): Full().one()
def test_half(): Half.bad()
def test_half_good(): Half().good()
def give(): return named_only
def test_given(): assert callable(give())
def test_name(): assert lonely.name == "lonely"
def test_command(): CliRunner().invoke(publish_it, ["--out", "x"])


def test_wraps():
    @wraps
    def inner(): pass
''',
    "src/open/__init__.py": "from .all import *\n",
    "tests/tool.py": "import click\n\n@click.command()\ndef in_tests(): pass\n",
    "docs/use.md": '''\
# Use

`Store.load`, `Store.size`, `Store.limit`, `Store.inherited()` and `app.passes` work.
`Foreign.what`, `Loose.what`, `other.what`, `app.json`, `open.what`, `Plain.register()`, `Store.mro()` and `untested` cannot be told.

## Old

Call {meth}`~Store.remove`, `app.gone()` or {meth}`it <Plain.stop>`.

```
`Store.in_a_block`
```

## Documented

`untested()` and `unrun()` do things.
''',
    "CHANGES.md": "# 1.0\n\nRemove `Store.ancient`.\n",
}
RESULTS = {"passes": "", "fails": "<failure message='no'/>", "skipped": "<skipped/>",
           "named": "", "given": "", "name": "", "path": "", "load": "", "full": "", "half": "<error/>", "half_good": "",
           "command": "", "wraps": ""}
CORE = "implementation:src/app/core.py::"


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo, self.db = self.tmp / "repo", str(self.tmp / "index" / "atoms.sqlite")
        self.repo.mkdir()
        self.reviews = str(self.tmp / "index" / "reviews.jsonl")
        git(self.repo, "init", "-q")
        self.build(FILES)

    def build(self, files, results=RESULTS):
        write(self.repo, files)
        sha = commit(self.repo)
        build_snapshot(self.repo, self.db, repo_name="demo")
        if results:
            report = self.tmp / "junit.xml"
            report.write_text("<testsuite>" + "".join(
                f'<testcase classname="tests.test_core" name="test_{name}">{body}</testcase>'
                for name, body in results.items()) + "</testsuite>", encoding="utf-8")
            import_results(self.db, str(report), commit=sha)

    def status(self, name):
        with Snapshot(self.db) as snapshot:
            atom = next(a for a in snapshot.named(name) if a["kind"] != "document")
            alone = Verifier(snapshot, Reviews(self.reviews, "demo")).status(atom)
            bulk = Verifier(snapshot, Reviews(self.reviews, "demo"))
            bulk.preload()
            self.assertEqual(alone, bulk.status(atom))
            return alone

    def pending(self, kb=None):
        with Snapshot(self.db) as snapshot:
            return collect(snapshot, Reviews(self.reviews, "demo"), kb)

    def ids(self, reason, **options):
        return [item["id"] for item in self.pending(**options)["found"][reason]]

    def review(self, query, verdict="confirmed", note="", kb=None):
        with Snapshot(self.db) as snapshot:
            item, mark = reviewable(snapshot, query, kb)
            return record(self.reviews, snapshot, item, mark, verdict, "Li", note)

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main([args[0], "--db", self.db, *args[1:]])
        return code, out.getvalue()

    # status

    def test_what_a_test_proves(self):
        for name, state, gap in (
                ("passes", "verified", None), ("fails", "failing", None),
                ("skipped", "unverified", "results"), ("unrun", "unverified", "results"),
                ("untested", "unverified", "tests"), ("named_only", "unverified", "tests"),
                ("wraps", "verified", None), ("Store.path", "verified", None),
                ("publish", "verified", None), ("publish_it", "verified", None),
                ("lonely", "unverified", "tests")):
            status = self.status(name)
            self.assertEqual((status.state, status.gap), (state, gap), name)

    def test_a_class_needs_all_its_public_methods(self):
        self.assertEqual(self.status("Full").state, "verified")
        self.assertEqual(self.status("Half").state, "failing")
        store = self.status("Store")
        self.assertEqual(store.state, "partial")
        self.assertIn("3 个公开方法中 2 个已验证", store.text())
        self.review("Store.save_all")
        self.assertEqual(self.status("Store").state, "verified")

    def test_one_failure_outweighs_a_pass_and_a_review(self):
        self.review("fails")
        self.assertEqual(self.status("fails").state, "failing")
        self.build({"tests/test_core.py": FILES["tests/test_core.py"]
                    + "def test_again(): fails()\n"}, RESULTS | {"again": ""})
        self.assertEqual(self.status("fails").state, "failing")

    # reviews

    def test_a_review_holds_until_the_code_changes(self):
        self.review("untested")
        self.assertEqual(self.status("untested").state, "verified")
        self.build({"new.py": "def other(): pass\n",
                    "src/app/core.py": "# moved down\n" + FILES["src/app/core.py"]})
        self.assertEqual(self.status("untested").state, "verified")
        self.build({"src/app/core.py": FILES["src/app/core.py"].replace(
            "def untested(): pass", "def untested(): return 1")})
        status = self.status("untested")
        self.assertEqual(status.state, "unverified")
        self.assertIn("审核已失效", status.text())
        self.assertEqual(self.ids("lapsed"), [CORE + "untested"])
        self.review("untested")
        self.assertEqual(self.ids("lapsed"), [])

    def test_a_review_of_a_command_covers_its_options(self):
        self.assertEqual(self.review("lonely")["id"], CORE + "lonely")
        self.assertEqual(self.status("lonely").state, "verified")
        self.build({"src/app/core.py": FILES["src/app/core.py"].replace(
            '@click.command("lonely")', '@click.command("lonely")\n@click.option("--now")')})
        self.assertEqual(self.ids("lapsed"), [CORE + "lonely"])

    def test_a_fault_lapses_too_and_counts_for_the_class(self):
        self.review("Full.one", "wrong", "no")
        self.assertEqual(self.status("Full").state, "disputed")
        self.build({"src/app/core.py": FILES["src/app/core.py"].replace(
            "def one(self): pass", "def one(self): return 1")})
        self.assertEqual(self.status("Full.one").state, "verified")
        self.assertEqual((self.ids("disputed"), self.ids("lapsed")), ([], [CORE + "Full.one"]))

    def test_a_class_review_does_not_hide_a_faulty_method(self):
        self.review("Full.one", "wrong", "no")
        self.review("Full")
        self.assertEqual(self.status("Full").state, "disputed")
        self.review("Full.one")
        self.assertEqual(self.status("Full").state, "verified")
        self.review("Full.one", "wrong", "no")
        self.assertEqual(self.status("Full").state, "disputed")

    def test_a_class_of_tests(self):
        self.build({"tests/test_more.py": "class TestIt:\n    def test_a(self): pass\n"})
        self.assertEqual(self.status("TestIt").state, "unverified")
        self.assertEqual(self.run_cli("evidence", "--q", "TestIt")[0], 0)

    def test_a_class_with_some_methods_awaiting_results(self):
        self.build({}, results={"half_good": "<skipped/>"})
        status = self.status("Store")
        self.assertEqual((status.state, status.gap), ("unverified", "results"))

    def test_a_review_of_something_gone(self):
        self.review("untested")
        self.build({"src/app/core.py": FILES["src/app/core.py"].replace(
            "def untested(): pass", "")})
        item, = self.pending()["found"]["lapsed"]
        self.assertIn("已不存在", item["why"])
        self.assertIn(CORE + "untested", render(self.pending()))

    def test_a_review_may_find_fault(self):
        self.review("passes", "wrong", "returns nothing")
        self.assertEqual(self.status("passes").state, "disputed")
        item, = self.pending()["found"]["disputed"]
        self.assertIn("returns nothing", item["why"])
        self.review("passes")
        self.assertEqual(self.status("passes").state, "verified")
        self.assertEqual(self.ids("disputed"), [])

    def test_reviews_are_checked(self):
        with self.assertRaises(SnapshotError):
            self.review("passes", "wrong")
        for query in ("nothing", "test_passes", "Use"):
            with self.assertRaises(SnapshotError):
                self.review(query)
        self.assertFalse(os.path.exists(self.reviews))
        self.review("passes")
        with open(self.reviews, "a", encoding="utf-8") as fh:
            fh.write('{"id": 1}\n')
        with self.assertRaisesRegex(SnapshotError, "第 2 行"):
            self.review("passes")

    def test_reviews_of_another_repository_are_not_used(self):
        self.review("untested")
        entry = json.loads(Path(self.reviews).read_text(encoding="utf-8"))
        Path(self.reviews).write_text(json.dumps(entry | {"repo": "other"}), encoding="utf-8")
        self.assertEqual(self.status("untested").state, "unverified")
        self.assertIn("1 条属于别的仓库", render(self.pending()))

    # the queue

    def test_documents_are_held_against_the_code(self):
        found = self.pending()["found"]["mismatch"]
        self.assertEqual([item["id"] for item in found], ["document:docs/use.md::Use / Old"])
        self.assertEqual((found[0]["line"], found[0]["why"]),
                         (8, "Store 没有 remove；app 没有 gone；Plain 没有 stop"))

    def test_a_reviewed_section_comes_back_when_it_changes(self):
        section = "document:docs/use.md::Use / Old"
        self.review(section, note="names of another project")
        self.assertEqual(self.ids("mismatch"), [])
        self.build({"README.md": "# Hello\n"})
        self.assertEqual(self.ids("mismatch"), [])
        self.build({"docs/use.md": FILES["docs/use.md"].replace("Call", "Always call")})
        self.assertEqual(self.ids("mismatch"), [section])
        self.review(section, "wrong", "remove is gone")
        self.assertEqual((self.ids("mismatch"), self.ids("disputed")), ([], [section]))
        self.build({"docs/use.md": "# Use\n\n## Old\n\nNothing.\n"})
        self.assertEqual((self.ids("disputed"), self.ids("lapsed")), ([], []))

    def test_failing_tests_are_listed_once(self):
        items = self.pending()["found"]["failing"]
        self.assertEqual([item["id"].rpartition("::")[2] for item in items],
                         ["test_fails", "test_half"])
        self.assertIn("fails", items[0]["why"])

    def test_documented_or_commands_without_a_check(self):
        self.assertEqual(self.ids("untested"), [CORE + "untested", CORE + "lonely"])
        result = self.pending()
        self.assertEqual(result["waiting"], 1)  # unrun
        self.review("untested")
        self.assertEqual(self.ids("untested"), [CORE + "lonely"])

    def test_without_results_nothing_is_verified(self):
        self.build({}, results=None)
        self.assertEqual(self.status("passes").gap, "results")
        text = render(self.pending())
        self.assertIn("还没有导入测试结果", text)
        self.assertNotIn(CORE + "passes", text)

    def test_old_requirement_pages(self):
        kb = self.tmp / "kb"
        row = "| [{0}](https://x/{0}) | 种子 | `{1}` (L4) |\n"
        write(kb, {
            "requirements/a.md": "# a\n\n## 相关文件 / 函数\n\n| 文件 | 关联 | 命中符号 |\n| --- |\n"
                                 + row.format("src/app/core.py", "passes")
                                 + row.format("src/app/core.py", "old_name")
                                 + row.format("src/app/removed.py", "x") + "\n## 调用链\n",
            "requirements/good.md": "\n## 相关文件 / 函数\n\n"
                                    + row.format("src/app/core.py", "Store.load"),
            "requirements/foreign.md": "\n## 相关文件 / 函数\n\n" + row.format("else.py", "x")})
        result = self.pending(kb=str(kb))
        item, = result["found"]["history"]
        self.assertEqual((item["id"], item["line"]), ("requirement:a", 8))
        self.assertIn("src/app/core.py 没有 old_name；src/app/removed.py 不存在", item["why"])
        self.assertEqual(result["foreign"], 1)
        self.review("requirement:a", kb=str(kb))
        self.assertEqual(self.ids("history", kb=str(kb)), [])
        page = kb / "requirements" / "a.md"
        page.write_text(page.read_text(encoding="utf-8") + "more\n", encoding="utf-8")
        self.assertEqual(self.ids("history", kb=str(kb)), ["requirement:a"])
        for query, folder in (("requirement:a", None), ("requirement:good", str(kb))):
            with self.assertRaises(SnapshotError):
                self.review(query, kb=folder)
        with self.assertRaises(SnapshotError):
            self.pending(kb=str(self.tmp))

    # commands

    def test_command_line(self):
        code, text = self.run_cli("pending", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertIn("（untested）：2 项，列出 1 项", text)
        self.assertNotIn("mismatch", self.run_cli("pending", "--reason", "failing")[1])
        self.assertEqual(self.run_cli("review", "--q", "untested", "--verdict", "confirmed",
                                      "--by", "Li")[0], 0)
        self.assertTrue(os.path.exists(self.reviews))
        for args in (("evidence", "--q", "untested"), ("find", "--q", "untested")):
            self.assertRegex(self.run_cli(*args)[1], "验证状态：已验证：Li 于 .* 审核确认")
        self.assertIn("验证状态：测试没通过", self.run_cli("evidence", "--q", "fails")[1])
        self.assertNotIn("验证状态", self.run_cli("evidence", "--q", "test_fails")[1])


if __name__ == "__main__":
    unittest.main(verbosity=1)
