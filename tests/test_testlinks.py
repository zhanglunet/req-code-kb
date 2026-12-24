"""Links from tests to what they use, and imported test results."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_atoms import commit, git, write

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.cli import main
from reqkb.results import import_results

CLI = '''\
import click

@click.group()
@click.option("--json", is_flag=True)
@click.option("--home")
def cli(json, home): pass

@cli.group()
def config(): pass

@config.command("set")
@click.argument("key")
def set_value(key): pass

@click.command()
def late(): pass

cli.add_command(late, name="later")
'''


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "repo")
        self.db = os.path.join(tmp.name, "atoms.sqlite")
        os.mkdir(self.root)
        git(self.root, "init", "-q")

    def build(self, files):
        write(self.root, files)
        self.sha = commit(self.root)
        build_snapshot(self.root, self.db)

    def links(self, test):
        with Snapshot(self.db) as snapshot:
            return {(link["target"].partition(":")[2], link["via"], link["candidates"])
                    for link in snapshot.links(f"test:{test}")}


class LinkTest(Base):
    def check(self, source, expected, files=None):
        """``source`` is the body of tests/test_x.py; targets by short name."""
        self.build({"src/pkg/__init__.py": "from .core import Runner as Runner\n",
                    "src/pkg/core.py": "class Base:\n    def stop(self): pass\n\n"
                                       "class Runner(Base):\n    def go(self): pass\n\n"
                                       "def helper(): pass\n",
                    "tests/test_x.py": source} | (files or {}))
        found = {(target.rpartition("::")[2], via)
                 for target, via, _ in self.links("tests/test_x.py::test_a")}
        self.assertEqual(found, set(expected))

    def test_imports_and_reexports(self):
        self.check("from pkg import Runner\nimport pkg.core as c\n"
                   "def test_a():\n    Runner()\n    x = c.helper\n",
                   {("Runner", "call"), ("helper", "reference")})

    def test_methods_of_instances(self):
        self.check("from pkg import Runner\n"
                   "def test_a():\n    r = Runner()\n    r.go()\n    r.stop()\n    r.data\n",
                   {("Runner", "call"), ("Runner.go", "call"), ("Base.stop", "call")})

    def test_same_name_elsewhere_is_no_link(self):
        self.check("from other import helper\nfrom json import loads\n"
                   "def test_a(pkg):\n    helper()\n    pkg.core.helper()\n    loads('1')\n",
                   set(), {"json.py": "def loads(): pass\n"})

    def test_annotations_are_no_use(self):
        self.check("from pkg import Runner\ndef test_a(r: Runner) -> Runner: r.go()\n", set())

    def test_calls_in_annotations_of_assignments(self):
        self.check("from pkg import Runner\nfrom pydantic import Field\n"
                   "size: Annotated[int, Field(gt=1), print(1)] = 3\n"
                   "def test_a():\n    x: Annotated[int, zip(1)] = Runner()\n",
                   {("Runner", "call")})

    def test_helpers_of_the_test_file(self):
        self.check("from pkg.core import helper\nimport pkg\n"
                   "def deep(): helper()\ndef run(): deep()\ndef test_a(): run()\n",
                   {("helper", "helper")})

    def test_helpers_reached_in_other_ways(self):
        for source in ("def run(): helper()\nalias = run\nother = alias\ndef test_a(): other()\n",
                       "def run(): helper()\ndef test_a():\n    alias = run\n    alias()\n",
                       "class H:\n    def run(self): helper()\ndef test_a(): H().run()\n",
                       "class H:\n    def run(self): helper()\n"
                       "def test_a():\n    h = H()\n    h.run()\n",
                       "class H:\n    @staticmethod\n    def run(): helper()\n"
                       "def test_a(): H.run()\n",
                       "class H:\n    def __init__(self): helper()\ndef test_a(): H()\n",
                       "class B:\n    def __init__(self): helper()\n"
                       "class H(B): pass\ndef test_a(): H()\n"):
            with self.subTest(source):
                self.check("from pkg.core import helper\n" + source, {("helper", "helper")})
        self.check("from pkg.core import helper\nclass H:\n    def run(self): helper()\n"
                   "def test_a(): H()\n", set())
        self.check("from pkg.core import helper\ndef run():\n    def field(): helper()\n"
                   "    helper()\nRESULT = run()\ndef test_a(): RESULT, RESULT.field\n", set())

    def test_self_is_an_instance_of_its_class(self):
        for body, via in (
                ("class TestT(Thing):\n    def test_a(self): self.work()\n", "call"),
                ("class TestT(Thing):\n    def test_a(self):\n        me = self\n"
                 "        def inner(): me.work()\n        inner()\n", "call"),
                ("class TestT(Thing):\n    @classmethod\n    def test_a(cls): cls.work\n",
                 "reference"),
                ("class TestT(Thing):\n    def run(self): self.work()\n"
                 "    def test_a(self): self.run()\n", "helper"),
                ("class Mixin:\n    def run(self): Thing.work(self)\nclass Other(Mixin): pass\n"
                 "class TestT(Other):\n    def test_a(self): self.run()\n", "helper")):
            with self.subTest(body):
                self.build({"m.py": "class Thing:\n    def work(self): pass\n",
                            "test_x.py": "from m import Thing\n" + body})
                self.assertEqual(self.links("test_x.py::TestT.test_a"),
                                 {("m.py::Thing.work", via, 1)})
        self.build({"test_x.py": "from m import Thing\nclass TestT(Thing):\n"
                                 "    @staticmethod\n    def test_a(v): v.work()\n"
                                 "    def test_b(self): self.data, self.test_a\n"})
        self.assertEqual(self.links("test_x.py::TestT.test_a"), set())
        self.assertEqual(self.links("test_x.py::TestT.test_b"), set())

    def test_result_of_a_function_does_not_have_its_inner_functions(self):
        self.build({"m.py": "def factory():\n    def run(): pass\n    return other()\n"
                            "class Box:\n    class Inner:\n        def run(self): pass\n",
                    "test_x.py": "from m import Box, factory\n"
                                 "def test_a(): factory().run()\n"
                                 "def test_b(): Box().Inner().run()\n"})
        self.assertEqual(self.links("test_x.py::test_a"), {("m.py::factory", "call", 1)})
        self.assertEqual({t for t, _, _ in self.links("test_x.py::test_b")},
                         {"m.py::Box", "m.py::Box.Inner", "m.py::Box.Inner.run"})

    def test_packages_with_many_star_imports_stay_cheap(self):
        names = [f"m{i}" for i in range(8)]
        files = {f"pkg/{name}.py": f"from . import *\ndef f_{name}(): pass\n" for name in names}
        files["pkg/__init__.py"] = "".join(f"from .{name} import *\n" for name in names)
        files["pkg/m0.py"] += "def m0(): pass\n"
        files["test_x.py"] = ("import pkg\nfrom pkg import missing, f_m7, m0\n"
                              "def test_a(): missing(); pkg.gone(); pkg.m1.gone()\n"
                              "def test_b(): f_m7(); m0()\n")
        with patch("reqkb.testlinks._MAX_STEPS", 200):
            self.build(files)
        self.assertEqual(self.links("test_x.py::test_a"), set())
        self.assertEqual(self.links("test_x.py::test_b"),
                         {("pkg/m7.py::f_m7", "call", 1), ("pkg/m0.py::m0", "call", 1)})

    def test_star_imported_names_equal_to_modules(self):
        self.build({
            "pkg/__init__.py": "from .Writer import *\nfrom .sub import *\n",
            "pkg/Writer.py": "class Writer:\n    @staticmethod\n    def save(): pass\n",
            "pkg/sub/__init__.py": "from . import tool\n",
            "pkg/sub/tool.py": "def run(): pass\n",
            "pkg/sub/other.py": "def go(): pass\n",
            "test_x.py": "from pkg import Writer, tool, other\n"
                         "def test_a(): Writer.save()\n"
                         "def test_b(): tool.run()\n"
                         "def test_c(): other.go()\n"
                         "def test_d(): Writer.gone()\n"})
        for test, target in (("a", "pkg/Writer.py::Writer.save"), ("b", "pkg/sub/tool.py::run"),
                             ("c", "pkg/sub/other.py::go"), ("d", "pkg/Writer.py::Writer")):
            self.assertEqual({link[0] for link in self.links(f"test_x.py::test_{test}")}, {target})

    def test_a_search_without_end_is_given_up(self):
        self.build({"m.py": "def f(): pass\n", "test_x.py": "from m import f\ndef test_a(): f()\n"})
        self.assertEqual(len(self.links("test_x.py::test_a")), 1)
        with patch("reqkb.testlinks._MAX_STEPS", 0):
            self.build({"m.py": "def f(): pass\n",
                        "test_x.py": "from m import f\ndef test_a(): f()\n"})
        self.assertEqual(self.links("test_x.py::test_a"), set())

    def test_first_line_that_uses_a_helper(self):
        self.build({"m.py": "def f(): pass\n", "test_x.py":
                    "from m import f\ndef run(): f()\ndef a(): run()\ndef b(): run()\n"
                    "def test_a():\n    a()\n    b()\n    a()\n"})
        with Snapshot(self.db) as snapshot:
            self.assertEqual([link["line"] for link in snapshot.links("test:test_x.py::test_a")],
                             [6])

    def test_own_methods_as_helpers(self):
        self.build({"m.py": "def f(): pass\n", "test_x.py":
                    "import unittest\nfrom m import f\nclass T(unittest.TestCase):\n"
                    "    def run_it(self): f()\n    def test_a(self): self.run_it()\n"})
        self.assertEqual(self.links("test_x.py::T.test_a"), {("m.py::f", "helper", 1)})

    def test_star_imports_and_cycles(self):
        self.check("from pkg.all import helper, nothing\ndef test_a(): helper(), nothing()\n",
                   {("helper", "call")},
                   {"src/pkg/all.py": "from .core import *\nfrom .loop import *\n",
                    "src/pkg/loop.py": "from .all import *\n"})

    def test_function_named_like_its_module(self):
        files = {"lib/__init__.py": "from .api import api\nfrom . import plain\n",
                 "lib/api.py": "def api(): pass\ndef other(): pass\n",
                 "lib/plain.py": "def f(): pass\n"}
        self.check("from lib import api, plain\nfrom lib.api import other\nimport lib\n"
                   "def test_a():\n    api()\n    plain\n    other()\n    plain.f()\n",
                   {("api", "call"), ("other", "call"), ("f", "call")}, files)

    def test_modules_importing_each_other_stay_fast(self):
        stars = "".join(f"from m{i} import *\n" for i in range(8))
        self.build({f"m{i}.py": f"{stars}V{i} = 1\n" for i in range(8)}
                   | {"m7.py": stars + "def f(): pass\n",
                      "test_x.py": "from m0 import f, gone\ndef test_a(): f(), gone()\n"})
        self.assertEqual(self.links("test_x.py::test_a"), {("m7.py::f", "call", 1)})

    def test_star_import_in_the_test_file(self):
        self.build({"a/__init__.py": "def top(): pass\n", "a/m.py": "def f(): pass\ndef g(): pass\n",
                    "a/t/__init__.py": "", "a/t/test_x.py":
                    "from ..m import *\nfrom .. import *\n"
                    "def test_a(g):\n    f(), g(), top(), len('')\n"})
        self.assertEqual(self.links("a/t/test_x.py::test_a"),
                         {("a/m.py::f", "call", 1), ("a/__init__.py::top", "call", 1)})

    def test_inner_functions_count_once_used(self):
        head = "from pkg.core import helper, Runner\ndef test_a(wrap):\n"
        self.check(head + "    def unused(): helper()\n"
                          "    class Unused:\n        def m(self): helper()\n", set())
        for body in ("    def used(): helper()\n    used()\n",
                     "    def deep(): helper()\n    def used(): deep()\n    used()\n",
                     "    @wrap\n    def used(): helper()\n",
                     "    def used(): pass\n    used()\n    def used(): helper()\n    used()\n",
                     "    def unused(a=helper()): Runner()\n",
                     "    class Used:\n        def m(self): helper()\n    Used().m()\n",
                     "    run = lambda: helper()\n    run()\n",
                     "    wrap(lambda x=helper(): x)\n"):
            with self.subTest(body):
                self.check(head + body, {("helper", "call")})
        for body in ("    def passed(): helper()\n    wrap(passed)\n",
                     "    wrap(lambda: helper())\n"):
            self.check(head + body, {("helper", "reference")})

    def test_what_a_helper_only_names_does_not_run(self):
        head = "from pkg.core import helper\n"
        for source, via in (
                ("def get(): return helper\ndef test_a(): assert callable(get())\n", "reference"),
                ("def get(): return helper\ndef test_a():\n    get()\n    helper()\n", "call"),
                ("def run(): helper()\ndef test_a(p): p.setattr('x', run)\n", "reference"),
                ("def deep(): helper()\ndef run(): deep()\ndef test_a(p): p(run)\n",
                 "reference"),
                ("def run(): helper()\ndef test_a(p):\n    p(run)\n    run()\n", "helper"),
                ("def run(): helper()\ndef test_a():\n    run()\n    x = helper\n", "helper"),
                ("def test_a():\n    f = helper\n    helper()\n", "call"),
                ("def test_a(p):\n    class H:\n        def m(self): helper()\n    p(H())\n",
                 "reference"),
                ("def test_a(): helper.cache_clear()\n", "reference"),
                ("def clear(): helper.cache_clear()\ndef test_a(): clear()\n", "reference")):
            with self.subTest(source):
                self.check(head + source, {("helper", via)})

    def test_coroutines_and_generators_run_when_consumed(self):
        core = {"src/pkg/core.py": "async def helper(): pass\n"}, \
            {"src/pkg/core.py": "def helper():\n    if x: yield 1\n"}
        for source, via in (
                ("def test_a(): helper().close()", "reference"),
                ("def test_a(): assert isinstance(helper(), object)", "reference"),
                ("def test_a():\n    x = helper()\n    x.close()", "reference"),
                ("def test_a(): x = (i for i in helper())", "reference"),
                ("def test_a(): x = (i for i in (j for j in helper()))", "reference"),
                ("def test_a(): x = enumerate(helper())", "reference"),
                ("def test_a(): x = zip(y, map(str, helper()))", "reference"),
                ("def test_a():\n    x = (i for i in helper())\n    y = (i for i in x)", "reference"),
                ("from inspect import isgenerator\ndef test_a(): isgenerator(helper())", "reference"),
                ("import inspect\ndef test_a(): inspect.isgenerator(helper())", "reference"),
                # The file's own functions of these names are no builtins.
                ("def map(f, xs): return [f(x) for x in xs]\n"
                 "def test_a(): map(str, helper())", "call"),
                ("from eager import zip\ndef test_a(): zip(y, helper())", "call"),
                ("def test_a(filter): filter(None, helper())", "call"),
                ("def print(x): return list(x)\ndef test_a(): print(helper())", "call"),
                ("def isgenerator(x): return list(x)\ndef test_a(): isgenerator(helper())", "call"),
                ("def test_a(): console.print(helper())", "call"),
                ("def test_a(): list(i for i in helper())", "call"),
                ("def test_a():\n    x = (i for i in helper())\n    list(i for i in x)", "call"),
                ("def test_a():\n    for x in enumerate(helper()): pass", "call"),
                ("def test_a(): {x for x in helper()}", "call"),
                ("def test_a(): list(helper())", "call"),
                ("def test_a(): run(main=helper())", "call"),
                ("def test_a():\n    x = helper()\n    run(x)", "call"),
                ("def test_a(): helper().send(None)", "call"),
                ("def test_a():\n    for x in helper(): pass", "call"),
                ("def test_a(): [x for x in helper()]", "call"),
                ("def test_a(): x = [*helper()]", "call"),
                ("def test_a(): a, b = helper()", "call"),
                ("def test_a(): assert 1 in helper()", "call"),
                ("def test_a():\n    with helper(): pass", "call"),
                ("async def test_a(): await helper()", "call"),
                ("async def main(): await helper()\ndef test_a(): run(main())", "helper"),
                ("async def main(): await helper()\ndef test_a(): main().close()", "reference")):
            for files in core:
                with self.subTest(source, files=files):
                    self.check("from pkg.core import helper\n" + source + "\n",
                               {("helper", via)}, files)
        # In a comprehension, only the first iterable may yield.
        self.check("from pkg.core import helper\ndef test_a(): helper()\n",
                   {("helper", "reference")},
                   {"src/pkg/core.py": "def helper(): [x for x in (y for y in (yield))]\n"})
        # The inner generator is not this function's.
        self.check("from pkg.core import helper\ndef test_a(): helper()\n", {("helper", "call")},
                   {"src/pkg/core.py": "def helper():\n    def g(): yield\n"})
        self.build({"app.py": "import click\n@click.command()\n@wrap\nasync def cli(): pass\n",
                    "test_x.py": "from app import cli\ndef test_a(): cli.main([])\n"})
        self.assertIn(("app.py::cli", "call", 1), self.links("test_x.py::test_a"))

    def test_generator_expressions_run_when_consumed(self):
        for body, via in (("x = (helper() for _ in y)", "reference"),
                          ("x = (_ for _ in y if helper())", "reference"),
                          ("x = (_ for a in y for _ in helper())", "reference"),
                          ("x = (run() for _ in y)", "reference"),
                          ("x = (_ for _ in helper())", "call"),
                          ("x = [helper() for _ in y]", "call"),
                          ("assert any(helper() for _ in y)", "call"),
                          ("x = (helper() for _ in y); list(x)", "call"),
                          ("list(run() for _ in y)", "helper")):
            with self.subTest(body):
                self.check("from pkg.core import helper\ndef run(): helper()\n"
                           f"def test_a(y): {body}\n", {("helper", via)})
        self.check("from pkg.core import helper\ndef test_a(y): x = (helper() for _ in y)\n",
                   {("helper", "reference")})
        with Snapshot(self.db) as snapshot:  # where the call leads is known all the same
            self.assertEqual([call["linked"] for call in
                              snapshot.calls("test:tests/test_x.py::test_a")], [1])

    def test_properties_run_when_read(self):
        for body, via in (("T().size", "call"), ("T.size", "reference"), ("T().work", "reference"),
                          ("read()", "helper")):
            with self.subTest(body):
                self.build({"m.py": "class T:\n    @property\n    def size(self): pass\n"
                                    "    def work(self): pass\n",
                            "test_x.py": "from m import T\ndef read(): return T().size\n"
                                         f"def test_a(): {body}\n"})
                self.assertEqual({v for t, v, _ in self.links("test_x.py::test_a")
                                  if t.rpartition(".")[2] in ("size", "work")}, {via})

    def test_identical_modules_keep_their_own_imports(self):
        same = "from .impl import f\n" + "# padding\n" * 100
        self.build({f"{d}/{name}": text for d in "ab" for name, text in {
            "__init__.py": "", "mod.py": same, "impl.py": f"def f(): return '{d}'\n"}.items()}
            | {"test_x.py": "import a.mod, b.mod\ndef test_a(): a.mod.f()\n"
                            "def test_b(): b.mod.f()\n"})
        with Snapshot(self.db) as snapshot:
            self.assertEqual([f["path"] for f in snapshot.files("ignored")], ["b/mod.py"])
        for d in "ab":
            self.assertEqual(self.links(f"test_x.py::test_{d}"), {(f"{d}/impl.py::f", "call", 1)})

    def test_several_definitions_are_marked(self):
        self.build({"m.py": "import typing\nif A:\n    def f(): pass\nelse:\n    def f(): pass\n"
                            "@typing.overload\ndef g(a): ...\ndef g(a): pass\n",
                    "test_x.py": "import m\ndef test_a():\n    m.f()\n    m.g(1)\n"})
        self.assertEqual(self.links("test_x.py::test_a"),
                         {("m.py::f", "call", 2), ("m.py::f@2", "call", 2),
                          ("m.py::g@2", "call", 1)})

    def test_nearest_of_same_named_modules(self):
        self.build({f"{d}/{name}": text for d in "ab" for name, text in {
            "util.py": f"def f(): return '{d}'\n",
            "tests/test_x.py": f"from util import f\ndef test_a(): f()  # {d}\n"}.items()})
        self.assertEqual(self.links("b/tests/test_x.py::test_a"), {("b/util.py::f", "call", 1)})

    def commands(self, *invocations):
        self.build({"app.py": CLI, "test_x.py": "from app import cli\n" + "".join(
            f"def test_{i}(runner):\n    {text}\n" for i, text in enumerate(invocations))})
        with Snapshot(self.db) as snapshot:
            return [sorted(link["target"].rpartition("::")[2] for link in
                           snapshot.links(f"test:test_x.py::test_{i}")
                           if link["target"].startswith("interface"))
                    for i in range(len(invocations))]

    def test_subcommands(self):
        full = ["cli", "config", "set"]
        self.assertEqual(self.commands(
            'runner.invoke(cli, ["config", "set", "k"])',
            'runner.invoke(cli, "--json --home x config set")',
            'cli.main(args=["--home=x", "config", key])',
            'runner.invoke(cli, ["--home", "config"])',
            'runner.invoke(cli, ["--unknown", "config"])',
            'runner.invoke(cli, ["later"])',
            'runner.invoke(cli, [name, "config"])',
        ), [full, full, ["cli", "config"], ["cli"], ["cli"], ["cli", "late"], ["cli"]])

    def test_commands_run_when_invoked(self):
        both = {"cli": "call", "config": "call"}
        for text, expected in (
                ('r.invoke(cli, ["config", "set", "k"])', both | {"set": "call"}),
                ('r.invoke(cli, ["config", "set", "--help"])', both | {"set": "reference"}),
                ('r.invoke(cli, ["config"])', {"cli": "call", "config": "reference"}),
                ('r.invoke(cli, ["--help"])', {"cli": "reference"}),
                ("r.invoke(cli, arguments)", {"cli": "call"}),
                ("cli.main(arguments)", {"cli": "call"}),
                ("cli.callback()", {"cli": "call"}),
                ("cli.get_help(r)", {"cli": "reference"}),
                ('assert cli.name == "cli"', {"cli": "reference"}),
                ("print(cli)", {"cli": "reference"})):
            with self.subTest(text):
                self.commands(text)
                self.assertEqual({t.rpartition("::")[2]: via for t, via, _ in
                                  self.links("test_x.py::test_0") if t.startswith("app.py")
                                  and t.rpartition("::")[2] in ("cli", "config", "set")}, expected)

    def test_options_taking_several_values(self):
        def links(settings, given="'--pair', 'left', 'wrong', 'real'"):
            self.build({"app.py": "import click\n@click.group()\n"
                                  f"@click.option('--pair', {settings})\ndef cli(pair): pass\n"
                                  "@cli.command()\ndef wrong(): pass\n"
                                  "@cli.command()\ndef real(): pass\n",
                        "test_x.py": "from app import cli\ndef test_a(r):\n"
                                     f"    r.invoke(cli, [{given}])\n"})
            return {t.rpartition("::")[2] for t, _, _ in self.links("test_x.py::test_a")} - {"cli"}

        self.assertEqual(links("type=str"), {"wrong"})
        self.assertEqual(links("type=click.INT"), {"wrong"})
        for settings in ("type=(str, str)", "nargs=2", "type=click.Tuple([str, str])",
                         "type=(str, str), multiple=True"):
            self.assertEqual(links(settings), {"real"}, settings)
        inline = "'--pair=left', 'wrong', 'real'"
        self.assertEqual(links("type=str", inline), {"wrong"})
        self.assertEqual(links("type=(str, str)", inline), {"real"})
        self.assertEqual(links("type=PAIR", inline), set())
        for settings in ("type=PAIR", "multiple=True, default=[(1, 2)]", "nargs=N"):
            self.assertEqual(links(settings), set(), settings)

    def test_missing_fields_follow_the_links(self):
        self.build({"app.py": CLI, "test_x.py":
                    "from app import cli\ndef test_a(r): r.invoke(cli)\ndef test_b(r): pass\n"})
        with Snapshot(self.db) as snapshot:
            missing = {a["qualname"]: a["missing"] for a in snapshot.find("", limit=99)
                       if a["kind"] in ("test", "interface")}
        self.assertNotIn("target", missing["test_a"])
        self.assertIn("target", missing["test_b"])
        self.assertNotIn("tests", missing["cli"])
        self.assertIn("tests", missing["set"])


REPORT = '''<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
<testcase classname="tests.test_x" name="test_a[1]"/>
<testcase classname="tests.test_x" name="test_a[x[2]::y]"><failure message="bad&#10;more">t</failure></testcase>
<testcase classname="tests.test_x.TestT" name="test_b"><skipped type="pytest.xfail" message=""/></testcase>
<testcase classname="tests.test_x.TestT" name="test_c"><skipped type="pytest.skip" message="no"/></testcase>
<testcase classname="tests.test_x" name="test_c"/>
<testcase classname="" name="tests.test_y"><error message="collection failure"/></testcase>
</testsuite></testsuites>
'''


class ResultTest(Base):
    def setUp(self):
        super().setUp()
        self.build({"sub/tests/test_x.py":
                    "def test_a(v): pass\nclass TestT:\n    def test_b(self): pass\n"
                    "    def test_c(self): pass\ndef test_d(): pass\n"})
        self.report = os.path.join(self.root, "junit.xml")
        self.save(REPORT)

    def save(self, text):
        with open(self.report, "w", encoding="utf-8") as fh:
            fh.write(text)

    def load(self, **kwargs):
        return import_results(self.db, self.report,
                              **{"commit": self.sha, "root": "sub"} | kwargs)

    def results(self, name):
        with Snapshot(self.db) as snapshot:
            return [(r["outcome"], r["detail"], r["runtime"])
                    for r in snapshot.results(f"test:sub/tests/test_x.py::{name}")]

    def test_outcomes(self):
        counts = self.load(runtime="Python 3.13")
        self.assertEqual(counts, {"passed": 2, "failed": 1, "xfailed": 1, "skipped": 1,
                                  "error": 1, "unmatched": 2, "tests": 3})
        self.assertEqual(self.results("test_a"), [("passed", None, "Python 3.13"),
                                                  ("failed", "bad", "Python 3.13")])
        self.assertEqual(self.results("TestT.test_c"), [("skipped", "no", "Python 3.13")])
        self.assertEqual(self.results("test_d"), [])
        with Snapshot(self.db) as snapshot:
            self.assertEqual(snapshot.reports()[0]["unmatched"], 2)
            missing = {a["qualname"]: set(a["missing"]) for a in snapshot.find("test_", kind="test")}
        self.assertEqual(missing["test_a"], {"target"})
        self.assertEqual(missing["test_d"], {"target", "runtime", "result"})

    def test_reports_add_up_and_reimport_replaces(self):
        self.load()
        self.load()
        self.assertEqual(len(self.results("test_a")), 2)
        with Snapshot(self.db) as snapshot:
            self.assertIn("runtime", snapshot.find("test_a", kind="test")[0]["missing"])
        self.save(REPORT + "\n")
        self.load(runtime="3.10")
        self.assertEqual(len(self.results("test_a")), 4)
        build_snapshot(self.root, self.db)
        self.assertEqual(self.results("test_a"), [])

    def test_root_must_fit(self):
        self.assertEqual(self.load(root=".")["unmatched"], 6)
        self.assertEqual(self.load(root="./sub/")["unmatched"], 2)

    def test_refusals_leave_the_snapshot_alone(self):
        self.load()
        for kwargs in ({"commit": "0" * 40}, {"commit": "HEAD"}, {"commit": self.sha[:6]}):
            with self.subTest(kwargs), self.assertRaises(SnapshotError):
                self.load(**kwargs)
        for text in ("<testsuite>", "<html/>", "<testsuite/>",
                     '<!DOCTYPE t [<!ENTITY a "b">]><testsuite><testcase name="&a;"/></testsuite>'):
            self.save(text)
            with self.subTest(text), self.assertRaises(SnapshotError):
                self.load()
        self.assertEqual(len(self.results("test_a")), 2)

    def test_command_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["results", "--db", self.db, "--report", self.report, "--root", "sub",
                  "--commit", self.sha[:12], "--runtime", "3.13"])
            main(["atoms", "--db", self.db, "--q", "test_a"])
        self.assertIn("2 个用例对不上", out.getvalue())
        self.assertIn("结果：通过 1，失败 1（3.13，junit.xml）", out.getvalue())
        self.assertIn("test_a[x[2]::y]：bad", out.getvalue())


if __name__ == "__main__":
    unittest.main()
