"""Atom index: snapshots of a commit, their sources and their gaps."""

import contextlib
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.cli import main
from reqkb.parse import parse_repo
from reqkb.treesitter import OptionalLanguageError, load_language

APP = '''\
import os.path
from . import helpers as h


@property
def twice():
    pass


def twice(a, *, b: int = 1) -> str:
    len(a)
    h.shared()
    table[a]()

    def test_inner():
        only_here()


class Box(dict):
    async def get(self):
        return twice(self)


def only_here():
    pass


if __name__ == "__main__":
    only_here()
'''
FILES = {
    "app.py": APP,
    "one.py": "def shared():\n    pass\n",
    "two.py": "def shared():\n    pass\n\n\nVALUE = 1\n",
    "bad.py": "x = 1\ndef broken(:\n",
    "deep.py": "x = " + "-" * 20000 + "1\n",
    "latin.md": "# caf\u00e9\n".encode("latin-1"),
    "binary.md": b"a\0b",
    "docs/guide.md": "# Guide\n\nIntro\f here.\n\n## Setup\ntext\n### Deeper\n\n## Setup\nmore\n",
    "copy/deep/guide.md": "# Guide\n\nIntro\f here.\n\n## Setup\ntext\n### Deeper\n\n## Setup\nmore\n",
    "build/out.py": "def generated():\n    pass\n",
    "big.md": "x" * 200_001,
    "lib.min.js": "f()",
    "~$guide.md": "lock",
    "run.sh": "echo hi\n",
    "data.json": "{}",
    "tests/test_app.py": '''\
import unittest


def test_plain():
    def test_nested():
        pass


class TestBox:
    def test_get(self):
        pass


class Helper:
    def test_not_collected(self):
        pass
''',
    "checks.py": "class Case(unittest.TestCase):\n    def test_it(self):\n        pass\n",
}


def git(root, *args):
    return subprocess.run(
        ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "core.autocrlf=false", *args],
        check=True, capture_output=True, text=True).stdout.strip()


def write(root, files):
    for name, content in files.items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content if isinstance(content, bytes) else content.encode())


def commit(root):
    git(root, "add", "-A", "-f")
    git(root, "commit", "-qm", "x", "--allow-empty")
    return git(root, "rev-parse", "HEAD")


class AtomIndexTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(self._tmp.name, "repo")
        self.db = os.path.join(self._tmp.name, "out", "atoms.sqlite")
        os.mkdir(self.root)
        git(self.root, "init", "-q")

    def build(self, files, **kwargs):
        write(self.root, files)
        sha = commit(self.root)
        build_snapshot(self.root, self.db, **kwargs)
        return sha

    def open(self):
        snapshot = Snapshot(self.db)
        self.addCleanup(snapshot.__exit__)
        return snapshot

    def test_every_file_is_accounted_for(self):
        self.build(FILES)
        snapshot = self.open()
        got = {row["path"]: (status, row["reason"])
               for status in ("ok", "error", "ignored", "unsupported")
               for row in snapshot.files(status)}
        self.assertEqual(got, {
            "app.py": ("ok", None), "one.py": ("ok", None), "two.py": ("ok", None),
            "checks.py": ("ok", None), "tests/test_app.py": ("ok", None),
            "docs/guide.md": ("ok", None),
            "bad.py": ("error", "syntax-error"),
            "deep.py": ("error", "too-complex"),
            "latin.md": ("error", "undecodable"),
            "binary.md": ("ignored", "binary"),
            "copy/deep/guide.md": ("ignored", "duplicate"),
            "build/out.py": ("ignored", "directory"),
            "big.md": ("ignored", "oversized"),
            "lib.min.js": ("ignored", "minified"),
            "~$guide.md": ("ignored", "temp"),
            "run.sh": ("unsupported", "language-disabled"),
            "data.json": ("unsupported", "file-type"),
        })
        self.assertEqual(snapshot.file_counts(), {
            "scanned": 17, "ok": 6, "error": 3, "ignored": 6, "unsupported": 2})
        details = {row["path"]: row["detail"] for row in
                   snapshot.files("ignored") + snapshot.files("error")}
        self.assertEqual(details["copy/deep/guide.md"], "docs/guide.md")
        self.assertIn("2", details["bad.py"])
        self.assertEqual(snapshot.atom_counts()["interface"], 0)

    def test_same_files_and_symbols_as_build(self):
        self.build(FILES)
        files = parse_repo(self.root)
        snapshot = self.open()
        self.assertEqual({row["path"] for status in ("ok", "error")
                          for row in snapshot.files(status)}, set(files))
        self.assertEqual(
            {(a["path"], a["qualname"]) for a in snapshot.find("", limit=1000)
             if a["kind"] in ("implementation", "test") and a["type"] != "script"},
            {(path, name) for path, info in files.items() for name in info.symbols})

    def test_implementation_atoms(self):
        self.build(FILES)
        atoms = [(a["id"].split("::")[1], a["type"], a["signature"],
                  a["start_line"], a["end_line"], a["missing"])
                 for a in self.open().find("app.py") if a["path"] == "app.py"]
        self.assertEqual(atoms, [
            ("twice", "function", "def twice()", 5, 7, []),
            ("twice@2", "function", "def twice(a, *, b: int=1) -> str", 10, 16, []),
            ("twice.test_inner", "function", "def test_inner()", 15, 16, []),
            ("Box", "class", "class Box(dict)", 19, 21, []),
            ("Box.get", "method", "async def get(self)", 20, 21, []),
            ("only_here", "function", "def only_here()", 24, 25, []),
            ("__main__", "script", None, 28, 29, ["signature"]),
        ])

    def test_calls_keep_what_is_unknown(self):
        self.build(FILES)
        snapshot = self.open()
        calls = snapshot.calls("implementation:app.py::twice@2")
        self.assertEqual([(c["line"], c["name"], c["scope"], c["candidates"]) for c in calls],
                         [(11, "len", None, 0), (12, "shared", "repo", 2), (13, None, None, 0)])
        self.assertEqual([a["path"] for a in snapshot.candidates(calls[1])],
                         ["one.py", "two.py"])
        self.assertEqual(snapshot.candidates(calls[0]), [])
        in_file = snapshot.calls("implementation:app.py::Box.get")[0]
        self.assertEqual([a["start_line"] for a in snapshot.candidates(in_file)], [5, 10])
        self.assertEqual([c["name"] for c in snapshot.calls("implementation:app.py::__main__")],
                         ["only_here"])
        self.assertEqual(snapshot.call_counts(),
                         {"total": 6, "one": 2, "several": 2, "none": 1, "dynamic": 1})

    def test_imports_are_kept_as_written(self):
        self.build(FILES)
        rows = sqlite3.connect(self.db).execute(
            "SELECT line, module, name FROM imports WHERE path = 'app.py'").fetchall()
        self.assertEqual(rows, [(1, "os.path", None), (2, ".", "helpers")])

    def test_interfaces_point_at_their_implementation(self):
        self.build({"cli.py": """import os, click, argparse

ROOT = os.environ["ROOT"]


@click.group()
def cli():
    pass


@cli.command("run")
def run_it():
    return os.getenv("HOME"), run()


def run():
    pass


if __name__ == "__main__":
    cli(auto_envvar_prefix="X")
"""})
        snapshot = self.open()
        found = {a["name"]: a for a in snapshot.find("", kind="interface")}
        self.assertEqual({name: a["implementation"] for name, a in found.items()}, {
            "ROOT": None, "cli": "implementation:cli.py::cli",
            "run": "implementation:cli.py::run_it", "HOME": "implementation:cli.py::run_it",
            "X_*": "implementation:cli.py::__main__"})
        self.assertIn("implementation", found["ROOT"]["missing"])
        self.assertEqual(found["run"]["details"]["parent"], "cli")
        self.assertEqual(snapshot.other_frameworks(), {"argparse": 1})
        # A command name is not a function a call can lead to.
        call = next(c for c in snapshot.calls("implementation:cli.py::run_it")
                    if c["name"] == "run")
        self.assertEqual(call["candidates"], 1)
        self.assertEqual([a["id"] for a in snapshot.candidates(call)],
                         ["implementation:cli.py::run"])

    def test_documents_cover_the_text_before_the_first_section(self):
        self.build(FILES)
        atoms = self.open().find("docs/guide.md", kind="document")
        self.assertEqual([(a["type"], a["qualname"], a["start_line"], a["end_line"])
                          for a in atoms],
                         [("preamble", "Guide", 1, 4), ("section", "Guide / Setup", 5, 8),
                          ("section", "Guide / Setup", 9, 10)])
        self.assertEqual(len({a["id"] for a in atoms}), 3)

    def test_tests_are_those_a_runner_would_collect(self):
        self.build(FILES)
        atoms = self.open().find("", kind="test")
        self.assertEqual([a["qualname"] for a in atoms],
                         ["Case.test_it", "test_plain", "TestBox.test_get"])
        self.assertEqual(atoms[0]["missing"], ["target", "runtime", "result"])

    def test_reads_the_commit_not_the_working_tree(self):
        first = self.build({"a.py": "def old():\n    pass\n"})
        os.remove(os.path.join(self.root, "a.py"))
        write(self.root, {"b.py": "def new():\n    pass\n"})
        build_snapshot(self.root, self.db)
        with Snapshot(self.db) as snapshot:
            self.assertEqual([a["name"] for a in snapshot.find("")], ["old"])
        commit(self.root)
        build_snapshot(self.root, self.db)
        with Snapshot(self.db) as snapshot:
            self.assertEqual([a["name"] for a in snapshot.find("")], ["new"])
            self.assertEqual(snapshot.find("old"), [])
        build_snapshot(self.root, self.db, commit=first)
        self.assertEqual([a["name"] for a in self.open().find("")], ["old"])

    def test_subdirectory_keeps_paths_from_the_repository_root(self):
        write(self.root, {"pkg/a.py": "def f():\n    pass\n", "b.py": "def g():\n    pass\n"})
        commit(self.root)
        build_snapshot(os.path.join(self.root, "pkg"), self.db)
        snapshot = self.open()
        self.assertEqual([a["path"] for a in snapshot.find("")], ["pkg/a.py"])
        self.assertEqual(snapshot.info["root"], "pkg/")

    def test_failed_rebuild_keeps_the_old_snapshot(self):
        self.build({"a.py": "def old():\n    pass\n"})
        write(self.root, {"a.py": "def new():\n    pass\n"})
        commit(self.root)

        def fail(*_args, **_kwargs):
            raise RuntimeError("stop")
        with patch("reqkb.atoms.json.dumps", side_effect=fail), self.assertRaises(RuntimeError):
            build_snapshot(self.root, self.db)
        self.assertEqual([a["name"] for a in self.open().find("")], ["old"])

    def test_an_open_reader_never_mixes_two_commits(self):
        first = self.build({"a.py": "def old():\n    pass\n"})
        write(self.root, {"a.py": "def new():\n    pass\n"})
        commit(self.root)
        with Snapshot(self.db) as snapshot, patch("reqkb.atoms.LOCK_TIMEOUT", 0.1):
            with self.assertRaisesRegex(SnapshotError, "正被"):
                build_snapshot(self.root, self.db)
            self.assertEqual(snapshot.info["commit"], first)
            self.assertEqual([a["name"] for a in snapshot.find("")], ["old"])
        build_snapshot(self.root, self.db)
        self.assertEqual([a["name"] for a in self.open().find("")], ["new"])

    def test_reading_during_a_rebuild_says_so(self):
        self.build({"a.py": "def old():\n    pass\n"})
        with contextlib.closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")
            with patch("reqkb.atoms.LOCK_TIMEOUT", 0.1), \
                    self.assertRaisesRegex(SnapshotError, "正被"):
                Snapshot(self.db)

    def test_ids_stay_distinct_whatever_the_names(self):
        files = {"g.md": "## Setup\na\n## Setup\nb\n## Setup@2\nc\n## Setup%402\nd\n"
                         "## h.md::X\ne\n"}
        if os.name != "nt":
            files["g.md::h.md"] = files["g.md::h.md.md"] = "## X\nother\n" * 5
        self.build(files)
        snapshot = self.open()
        self.assertEqual([a["id"] for a in snapshot.find("g.md") if a["path"] == "g.md"], [
            "document:g.md::Setup", "document:g.md::Setup@2", "document:g.md::Setup%402",
            "document:g.md::Setup%25402", "document:g.md::h.md::X"])

    def test_url_with_an_older_commit_branch_or_tag(self):
        first = self.build({"a.py": "def old():\n    pass\n"})
        git(self.root, "tag", "v1")
        git(self.root, "branch", "side")
        write(self.root, {"a.py": "def new():\n    pass\n"})
        commit(self.root)
        url = Path(self.root).as_uri()
        for name, expected in ((first, "old"), (first[:8], "old"), ("v1", "old"),
                               ("side", "old"), ("HEAD~1", "old"), ("HEAD", "new")):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["snapshot", "--repo", url, "--commit", name,
                                       "--db", self.db]), 0)
                with Snapshot(self.db) as snapshot:
                    self.assertEqual([a["name"] for a in snapshot.find("")], [expected])

    def test_other_files_are_never_replaced(self):
        write(self.root, {"a.py": ""})
        commit(self.root)
        other = os.path.join(self._tmp.name, "other.sqlite")
        with contextlib.closing(sqlite3.connect(other)) as db:
            db.execute("CREATE TABLE meta (mine)")
        text = os.path.join(self._tmp.name, "notes.txt")
        write(self._tmp.name, {"notes.txt": "keep me, I am not a database\n" * 50})
        for path in (other, text):
            with open(path, "rb") as fh:
                before = fh.read()
            with self.assertRaises(SnapshotError):
                build_snapshot(self.root, path)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), before)

    def test_search_takes_wildcards_literally(self):
        self.build({"a.py": "def a_b():\n    pass\n\n\ndef axb():\n    pass\n"})
        snapshot = self.open()
        self.assertEqual([a["name"] for a in snapshot.find("a_b")], ["a_b"])
        self.assertEqual(snapshot.find("%"), [])

    def test_links_are_not_followed(self):
        write(self.root, {"a.py": "def f():\n    pass\n"})
        try:
            os.symlink("a.py", os.path.join(self.root, "b.py"))
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        self.build({})
        self.assertEqual([r["reason"] for r in self.open().files("ignored")], ["symlink"])

    def test_command_line(self):
        self.build(FILES)
        git(self.root, "remote", "add", "origin", "https://me:secret@example.com/x.git")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["snapshot", "--repo", self.root, "--db", self.db]), 0)
            self.assertEqual(main(["atoms", "--db", self.db, "--q", "Box.get"]), 0)
            self.assertEqual(main(["snapshot", "--repo", self.root, "--db", self.db,
                                   "--commit", "missing"]), 1)
            self.assertEqual(main(["atoms", "--db", self.db + "x", "--q", "a"]), 1)
        text = out.getvalue()
        self.assertIn("扫描 17，成功 6，出错 3，忽略 6，不支持 2", text)
        self.assertIn("app.py#L20-L21", text)
        self.assertIn("数据与接口 0", text)
        self.assertIn("只收录 click 命令、环境变量、SQL 表和视图", text)
        self.assertIn("https://example.com/x@", text)
        self.assertNotIn("secret", text)
        self.assertIn("missing", err.getvalue())

    def test_optional_languages(self):
        try:
            for name in ("bash", "javascript", "sql"):
                load_language(name)
        except OptionalLanguageError:
            self.skipTest("optional parsers not installed")
        self.build({
            "a.sh": "f() { echo 1; }\nf() { $cmd; }\nf\n",
            "a.js": "class A { m() { a[0](); } }\nconst g = () => m();\n",
            "bad.js": "function ok() {}\nfunction ((( {\n",
            "a.sql": "CREATE TABLE t (id int);\nSELECT 1;\n",
        }, languages=("sql", "bash", "javascript"))
        snapshot = self.open()
        self.assertEqual(
            [(a["path"], a["qualname"], a["type"], a["start_line"])
             for a in snapshot.find("") if a["path"] != "bad.js"],
            [("a.js", "A", "class", 1), ("a.js", "A.m", "method", 1),
             ("a.js", "g", "function", 2), ("a.sh", "f", "function", 1),
             ("a.sh", "<module>", "script", 1), ("a.sh", "f", "function", 2),
             ("a.sql", "t", "table", 1), ("a.sql", "statement_2_1", "statement", 2)])
        self.assertEqual([(r["path"], r["reason"]) for r in snapshot.files("error")],
                         [("bad.js", "partial-parse")])
        self.assertIsNone(snapshot.calls("implementation:a.sh::f@2")[0]["name"])
        self.assertIsNone(snapshot.calls("implementation:a.js::A.m")[0]["name"])
        self.assertEqual(snapshot.calls("implementation:a.sh::<module>")[0]["candidates"], 2)


if __name__ == "__main__":
    unittest.main()
