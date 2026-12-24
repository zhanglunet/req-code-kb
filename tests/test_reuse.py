"""Snapshots that take over what did not change must equal full ones."""

import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_atoms import commit, git, write

from reqkb import atoms, records
from reqkb.atoms import build_snapshot
from reqkb.cli import main
from reqkb.treesitter import OptionalLanguageError, load_language

LONG = "# padding\n" * 60  # enough to look for copies
CORE = '''\
import os
import click

class Base:
    """Holds what can be stopped."""
    @property
    def size(self): return os.environ.get("SIZE", "1")

class Runner(Base):
    def go(self, *, fast: bool = False) -> int: return self.size

async def wait(): pass

@click.group()
def cli(): pass

@cli.command("set")
@click.option("--level", type=int, default=3)
def set_value(level): Runner().go()

@click.command()
def late(): pass

cli.add_command(late, name="later")
'''
FILES = {
    "pkg/__init__.py": "from .core import Runner as Runner\nfrom .more import *\n",
    "pkg/core.py": CORE,
    "pkg/more.py": "def helper(): pass\n",
    "pkg/__main__.py": "from .core import cli\ncli()\n",
    "one.py": LONG + "def same(): pass\n",
    "sub/two.py": LONG + "def same(): pass\n",
    "bad.py": "def broken(:\n",
    "odd.py": b"x = '\xff\xfe\x81'\ndef odd(): pass\n",
    "docs/guide.md": "# Guide\n\n## Running \U0001f600\nUse `Runner.go`.\n",
    "tests/test_core.py": '''\
import pkg
from click.testing import CliRunner
from pkg.core import cli, wait

def run(): pkg.helper()
def test_go(): pkg.Runner().go()
def test_size(): assert pkg.Runner().size
def test_run(): run(); wait()
def test_cli(): CliRunner().invoke(cli, ["set", "--level", "2"])
def test_late(): CliRunner().invoke(cli, ["later"])
''',
}


def contents(path):
    with contextlib.closing(sqlite3.connect(path)) as connection:
        return {table: connection.execute(
            f"SELECT * FROM {table}" + " WHERE key != 'created_at'" * (table == "meta")).fetchall()
            for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


class ReuseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "repo")
        self.db = os.path.join(tmp.name, "atoms.sqlite")
        os.mkdir(self.root)
        git(self.root, "init", "-q")
        write(self.root, FILES)
        commit(self.root)
        self.assertEqual(build_snapshot(self.root, self.db), {"read": 10, "reused": 0})

    def update(self, languages=()):
        """Counts of a snapshot over the old one, checked against a new one."""
        counts = build_snapshot(self.root, self.db, languages=languages)
        with tempfile.TemporaryDirectory() as tmp:
            fresh = os.path.join(tmp, "fresh.sqlite")
            build_snapshot(self.root, fresh, languages=languages)
            expected, found = contents(fresh), contents(self.db)
        for table in expected:
            self.assertEqual(found[table], expected[table], table)
        self.assertEqual(found.keys(), expected.keys())
        return counts["read"], counts["reused"]

    def change(self, files=None, gone=()):
        for path in gone:
            os.remove(os.path.join(self.root, path))
        write(self.root, files or {})
        commit(self.root)
        return self.update()

    def test_nothing_changed(self):
        self.assertEqual(self.update(), (1, 9))  # the copy is looked at each time
        self.assertEqual(self.update(), (1, 9))

    def test_each_kind_of_change(self):
        for name, files, gone, read in (
                ("add", {"new.py": "from pkg import helper\ndef more(): helper()\n"}, (), 1),
                # Tests of files left alone now find something else.
                ("edit", {"pkg/core.py": CORE.replace("def go", "def went")}, (), 1),
                ("break", {"pkg/core.py": CORE + "def (\n"}, (), 1),
                ("still broken", {"docs/guide.md": "# Guide\n"}, (), 1),
                ("mend", {"pkg/core.py": CORE}, (), 1),
                ("rename", {"pkg/other.py": FILES["pkg/more.py"]}, ("pkg/more.py",), 1),
                ("move", {"tests/helpers.py": CORE}, ("pkg/core.py",), 1),
                ("delete", {}, ("tests/helpers.py", "new.py"), 0),
                ("empty", {"pkg/__init__.py": ""}, (), 1)):
            with self.subTest(name):
                self.assertEqual(self.change(files, gone)[0], read + 1)

    def test_a_copy_takes_the_place_of_its_original(self):
        self.assertEqual(self.change(gone=["one.py"]), (1, 8))
        # The better path is the original again; the other is known, but a copy now.
        self.assertEqual(self.change({"one.py": FILES["one.py"]}), (1, 9))

    def test_languages_and_readers(self):
        write(self.root, {"run.sh": "greet() { echo hi; }\ngreet\n"})
        commit(self.root)
        self.assertEqual(self.update(), (1, 9))
        try:
            load_language("bash")
        except OptionalLanguageError:
            pass
        else:
            self.assertEqual(self.update(["bash"]), (2, 9))
            self.assertEqual(self.update(["bash"]), (1, 10))
            with patch.object(records, "parser_versions", return_value={"tree-sitter": "0"}):
                self.assertEqual(self.update(["bash"]), (2, 9))
        with patch.object(records, "_code_digest", return_value="changed"):
            self.assertEqual(self.update(), (10, 0))
        with patch.object(records.platform, "python_version", return_value="3.99"):
            self.assertEqual(self.update(), (10, 0))

    def test_unknown_parser_version(self):
        with patch.object(records.metadata, "version",
                          side_effect=records.metadata.PackageNotFoundError):
            self.assertEqual(set(records.readers(["bash"])), {"python", "markdown"})

    def test_too_complex_files_are_tried_again(self):
        self.change({"deep.py": "x = " + "-" * 20000 + "1\n"})
        self.assertEqual(self.update(), (2, 9))

    def test_other_formats_are_not_used(self):
        with patch.object(atoms, "FORMAT_VERSION", 5):
            build_snapshot(self.root, self.db)
        self.assertEqual(self.update(), (10, 0))

    def test_failed_update_keeps_the_old_snapshot(self):
        before = contents(self.db)
        write(self.root, {"new.py": "def new(): pass\n"})
        commit(self.root)
        with patch.object(atoms, "link_uses", side_effect=RuntimeError):
            self.assertRaises(RuntimeError, build_snapshot, self.root, self.db)
        self.assertEqual(contents(self.db), before)
        self.assertEqual(self.update(), (2, 9))

    def test_command_line(self):
        for extra, line in (((), "解析 1 个文件，沿用上次的结果 9 个"),
                            (("--full",), "解析 10 个文件，沿用上次的结果 0 个")):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(["snapshot", "--repo", self.root, "--db", self.db, *extra])
            self.assertIn(line, out.getvalue())


if __name__ == "__main__":
    unittest.main()
