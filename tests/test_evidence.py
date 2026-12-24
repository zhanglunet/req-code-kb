"""Evidence about one definition: relations, sources, gaps and budget."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.cli import main
from reqkb.evidence import MIN_BUDGET, ROLES, choose, gather, render, tokens
from reqkb.results import import_results

FILES = {
    "app/__init__.py": "",
    "app/core.py": '''\
from typing import overload

from .low import read as fetch


class Base:
    def stop(self):
        pass


class Store(Base):
    def load(self, key):
        self.check(key)
        self.stop()
        key.strip()
        key.flush()
        table[key]()
        return fetch(key)

    def check(self, key):
        return key


@overload
def pick(a: int): ...


def pick(a):
    return Store().load(a)


def recurse():
    recurse()


if __name__ == "__main__":
    pick(1)
''',
    "app/low.py": "def read(key):\n    return deep(key)\n\n\ndef deep(key):\n    return key\n",
    "app/other.py": "class A:\n    def flush(self): pass\n\n\nclass B:\n    def flush(self): pass\n",
    "app/cli.py": '''\
import click
from .core import pick


@click.group()
def cli():
    pass


@cli.command("fetch-one")
@click.argument("key")
def fetch_one(key):
    pick(key)
''',
    "tests/test_app.py": '''\
from app.core import Store, pick


def helper():
    return pick(1)


def test_pick():
    assert helper()


def test_load():
    Store().load("a")
''',
    "docs/guide.md": '''\
# Guide

## Loading
Call `Store.load` first, see pick and load.

## Commands
```
app fetch-one KEY
fetch-one-more
```

## Pick
Plain words.
''',
}


class EvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name) / "repo"
        for name, text in FILES.items():
            (cls.root / name).parent.mkdir(parents=True, exist_ok=True)
            (cls.root / name).write_text(text, encoding="utf-8")
        cls.git("init", "-q")
        cls.git("add", ".")
        cls.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
        cls.commit = cls.git("rev-parse", "HEAD").strip()
        cls.db = os.path.join(cls.temp.name, "atoms.sqlite")
        build_snapshot(str(cls.root), cls.db, repo_name="demo")

    @classmethod
    def git(cls, *args):
        return subprocess.run(["git", "-C", str(cls.root), *args], check=True,
                              capture_output=True, text=True, encoding="utf-8").stdout

    def gather(self, query, **options):
        with Snapshot(self.db) as snapshot:
            atom, = choose(snapshot, query)
            return gather(snapshot, atom, **options)

    def names(self, result, role):
        return [(item["qualname"], item["via"], item["depth"]) for item in result[role]]

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["evidence", "--db", self.db, *args])
        return code, out.getvalue() + err.getvalue()

    def test_relations_of_a_method(self):
        result = self.gather("Store.load")
        self.assertEqual(self.names(result, "uses"),
                         [("Store.check", "call", 1), ("Base.stop", "call", 1),
                          ("read", "call", 1)])
        self.assertEqual(self.names(result, "used_by"), [("pick", "call", 1)])
        self.assertEqual(self.names(result, "test"), [("test_load", "call", 1)])
        self.assertEqual([(d["name"], d["line"]) for d in result["document"]], [("Loading", 4)])
        self.assertEqual((result["outside_calls"], result["dynamic_calls"]), (1, 1))
        self.assertEqual(
            [(c["name"], c["line"], c["count"], c["candidates"]) for c in result["unconfirmed"]],
            [("flush", 16, 2, ["implementation:app/other.py::A.flush",
                               "implementation:app/other.py::B.flush"])])

    def test_depth_follows_uses_both_ways(self):
        self.assertEqual(self.gather("Store.load", depth=0)["uses"], [])
        result = self.gather("Store.load", depth=2)
        self.assertIn(("deep", "call", 2), self.names(result, "uses"))
        self.assertEqual(self.names(result, "used_by"),
                         [("pick", "call", 1), ("fetch_one", "call", 2),
                          ("__main__", "call", 2), ("helper", "call", 2)])
        self.assertIn("第 2 层，经 implementation:app/low.py::read", render(result))

    def test_command_and_its_function_are_one_subject(self):
        for query in ("fetch-one", "fetch_one"):
            result = self.gather(query)
            self.assertEqual([a["type"] for a in result["subject"]], ["command", "function"])
            self.assertEqual(self.names(result, "uses"),
                             [("pick", "call", 1), ("cli", "decorator", 1)])
            self.assertEqual([d["name"] for d in result["document"]], ["Commands"])
            self.assertIn("tests", result["missing"])
            self.assertNotIn("users", result["missing"])

    def test_class_includes_its_members(self):
        result = self.gather("Store")
        self.assertEqual([m["name"] for m in result["member"]], ["load", "check"])
        # Calls among the members are neither uses nor in doubt.
        self.assertEqual({n for n, _, _ in self.names(result, "uses")},
                         {"Base", "Base.stop", "read"})
        self.assertEqual([c["name"] for c in result["unconfirmed"]], ["flush"])

    def test_overloads_and_recursion(self):
        self.assertEqual(self.gather("pick")["subject"][0]["id"],
                         "implementation:app/core.py::pick@2")
        result = self.gather("recurse")
        self.assertEqual((result["uses"], result["used_by"], result["unconfirmed"]), ([], [], []))
        self.assertEqual(result["missing"], ["tests", "documents", "users"])

    def enter(self, context):  # enterContext needs Python 3.11
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def build(self, files):
        """A snapshot of other files, for one test."""
        root = Path(self.enter(tempfile.TemporaryDirectory()))
        for name, text in files.items():
            (root / name).write_text(text, encoding="utf-8")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c",
                     "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
        build_snapshot(str(root), str(root / "atoms.sqlite"))
        snapshot = self.enter(Snapshot(str(root / "atoms.sqlite")))
        return lambda name, **options: gather(snapshot, *choose(snapshot, name), **options)

    def test_calls_are_confirmed_one_by_one(self):
        ask = self.build({"m.py": """\
from low import read as fetch
class Store:
    def load(self): pass
class Other:
    def load(self): pass
    def make(self): pass
def both(other):
    Store().load()
    other.load()
def one_line(other): Store().load(), other.load()
def known(): Store().load(); Store().load()
def alias(): fetch()
def unknown_member(): Store.make()
""", "low.py": "def read(): pass\n"})
        for name, doubtful in (("both", [("load", 9)]), ("one_line", [("load", 10)]),
                               ("known", []), ("alias", []), ("unknown_member", [("make", 13)])):
            result = ask(name)
            self.assertEqual([(c["name"], c["line"]) for c in result["unconfirmed"]],
                             doubtful, name)
            self.assertEqual(result["outside_calls"], 0, name)

    def test_class_level_code_belongs_to_the_class(self):
        ask = self.build({"m.py": """\
def decorate(cls): return cls
def default(): pass
def inner(): pass
class Meta(type): pass
class Base: pass
@decorate
class Store(Base, metaclass=Meta):
    value = default()
    def load(self): inner()
class Empty:
    def load(self): inner()
"""})
        found = {(i["name"], i["via"], i["source"].rpartition("::")[2]) for i in ask("Store")["uses"]}
        self.assertEqual(found, {
            ("decorate", "decorator", "Store"), ("default", "call", "Store"),
            ("Base", "base", "Store"), ("Meta", "reference", "Store"),
            ("inner", "call", "Store.load")})
        self.assertEqual([i["qualname"] for i in ask("inner")["used_by"]],
                         ["Store.load", "Empty.load"])

    def test_budget_too_small_for_the_subject(self):
        ask = self.build({"m.py": f"def {'x' * 2200}(): pass\n"})
        with self.assertRaisesRegex(SnapshotError, "预算"):
            ask("x" * 2200, budget=500)
        self.assertLessEqual(tokens(render(ask("x" * 2200, budget=1000))), 1000)

    def test_helper_and_script_reach_the_subject(self):
        result = self.gather("pick")
        self.assertEqual(self.names(result, "test"), [("test_pick", "helper", 1)])
        self.assertIn(("__main__", "call", 1), self.names(result, "used_by"))
        self.assertEqual([d["name"] for d in result["document"]], [])

    def test_every_budget_is_kept_and_sources_are_exact(self):
        with Snapshot(self.db) as snapshot:
            for atom in snapshot.find("", limit=100):
                for budget in (MIN_BUDGET, 700, 4000):
                    result = gather(snapshot, atom, budget=budget, depth=3)
                    self.assertLessEqual(tokens(render(result)), budget)
                    for item in (i for role in ["subject", *ROLES] for i in result[role]):
                        self.assertIn(item["path"], FILES)
                        if excerpt := item["excerpt"]:
                            lines = FILES[item["path"]].split("\n")
                            self.assertEqual(excerpt["text"], "\n".join(
                                lines[excerpt["start_line"] - 1:excerpt["end_line"]]))
            atom, = choose(snapshot, "Store")
            small = gather(snapshot, atom, budget=MIN_BUDGET)
        shown = sum(len(small[role]) for role in ROLES)
        self.assertLess(shown, sum(small["total"][role] for role in ROLES))
        self.assertIn("，列出 ", render(small))

    def test_results_are_counted(self):
        self.assertIn("results", self.gather("Store.load")["missing"])
        report = os.path.join(self.temp.name, "junit.xml")
        Path(report).write_text(
            '<testsuite><testcase classname="tests.test_app" name="test_load"/></testsuite>',
            encoding="utf-8")
        import_results(self.db, report, commit=self.commit)
        self.addCleanup(build_snapshot, str(self.root), self.db, repo_name="demo")
        result = self.gather("Store.load")
        self.assertNotIn("results", result["missing"])
        self.assertIn("第 13 行调用；通过 1", render(result))

    def test_command_line(self):
        code, out = self.run_cli("--q", "Store.load", "--commit", self.commit[:8])
        self.assertEqual(code, 0)
        self.assertIn("app/core.py#L12-L18", out)
        code, out = self.run_cli("--q", "flush")
        self.assertEqual(code, 2)
        self.assertIn("有 2 个条目叫 flush", out)
        self.assertIn("implementation:app/other.py::B.flush", out)
        self.assertEqual(self.run_cli("--q", "implementation:app/other.py::B.flush")[0], 0)
        code, out = self.run_cli("--q", "Store.lo")
        self.assertEqual(code, 2)
        self.assertIn("app/core.py::Store.load", out)
        for args in (["--commit", "0" * 40], ["--budget", "10"]):
            self.assertEqual(self.run_cli("--q", "Store.load", *args)[0], 1)
        with Snapshot(self.db) as snapshot, self.assertRaises(SnapshotError):
            gather(snapshot, choose(snapshot, "Store")[0], depth=9)


if __name__ == "__main__":
    unittest.main()
