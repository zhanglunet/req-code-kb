"""Interfaces in the atom index: click commands, environment, SQL tables."""

import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from reqkb.interfaces import find_interfaces
from reqkb.names import Names
from reqkb.parse import _Visitor
from reqkb.treesitter import OptionalLanguageError, load_language, parse_code


def find(source):
    tree = ast.parse(source)
    visitor = _Visitor()
    visitor.visit(tree)
    return find_interfaces(visitor.definitions, Names(tree))


def one(source):
    items = find(source)
    assert len(items) == 1, items
    return items[0]


class CommandTest(unittest.TestCase):
    def test_command_with_parameters(self):
        item = one('''import click

@click.command("sync", help="x")
@click.option("--force", "-f", is_flag=True)
@click.argument("path", required=False)
@click.pass_context
def run(ctx, force, path):
    pass
''')
        self.assertEqual((item.type, item.name, item.start_line, item.end_line, item.owner),
                         ("command", "sync", 3, 8, 0))
        self.assertEqual(item.signature, "sync --force path")
        self.assertEqual(item.details["parameters"], [
            {"kind": "option", "declarations": ["--force", "-f"],
             "constraints": {"is_flag": "True"}},
            {"kind": "argument", "declarations": ["path"],
             "constraints": {"required": "False"}}])
        self.assertEqual(item.details["settings"], {"help": "'x'"})
        self.assertEqual(item.missing, ["output", "tests", "parent"])

    def test_names(self):
        for decorator, function, name, certain in (
                ("@click.command", "do_it", "do-it", True),
                ("@click.command()", "init_cmd", "init", False),
                ("@click.command(None)", "a", "a", True),
                ("@click.command(name='b')", "a", "b", True),
                ("@click.command(NAME)", "a", "const", True),
                ("@click.command(pick())", "a", "<dynamic>", False),
                ("@click.command(**settings)", "a", "a", False)):
            with self.subTest(decorator):
                item = one(f"import click\nNAME = 'const'\n{decorator}\n"
                           f"def {function}(): pass\n")
                self.assertEqual((item.name, "name" not in item.missing), (name, certain))

    def test_a_reassigned_constant_is_not_trusted(self):
        item = one("import click\nN = 'a'\ndef f():\n    global N\n    N = 'b'\n"
                   "@click.command(N)\ndef g(): pass\n")
        self.assertEqual(item.name, "<dynamic>")

    def test_groups_and_import_forms(self):
        items = find('''from click import group as make_group, option as opt
from .base import root

@make_group()
def cli(): pass

@cli.command()
@opt("--x")
def one(): pass

@root.sub.group("two")
def two(): pass
''')
        self.assertEqual([(i.type, i.name, i.details["parent"], len(i.details["parameters"]))
                          for i in items],
                         [("group", "cli", None, 0), ("command", "one", "cli", 1),
                          ("group", "two", "root.sub", 0)])

    def test_a_local_variable_does_not_hide_a_group(self):
        items = find("import click\nfrom lib import make\n"
                     "@click.group()\ndef layer(): pass\n"
                     "@layer.command()\ndef new():\n    layer = make()\n")
        self.assertEqual([i.name for i in items], ["layer", "new"])

    def test_other_packages_are_not_click(self):
        self.assertEqual(find("import typer\napp = typer.Typer()\n"
                              "@app.command()\ndef f(): pass\n"), [])
        self.assertEqual(find("import click, typer\napp = typer.Typer()\n"
                              "@app.command()\ndef f(): pass\n"), [])
        self.assertEqual(find("from .bot import bot\n@bot.command()\ndef f(): pass\n"), [])
        self.assertEqual(one("from flask import Flask\napp = Flask('x')\n"
                             "@app.cli.command()\ndef f(): pass\n").name, "f")

    def test_unread_decorators_are_named(self):
        def unread(helper, decorators="@click.command()\n@deco"):
            item = one(f"import click, functools\n{helper}\n{decorators}\ndef f(): pass\n")
            self.assertEqual("parameters" in item.missing,
                             bool(item.details["unread_decorators"]))
            return item.details["unread_decorators"]

        wraps = ("def deco(f):\n    'doc'\n    @functools.wraps(f)\n"
                 "    def inner(): pass\n    return inner")
        by_hand = "def deco(f):\n    def inner(): pass\n    inner.__name__ = 'x'\n    return inner"
        below = "@click.command()\n@deco\n@click.option('--x')"
        self.assertEqual(unread(wraps), [])
        self.assertEqual(unread(wraps, below), [])
        self.assertEqual(unread(by_hand), [])
        self.assertEqual(unread(by_hand, below), ["deco"])  # drops --x
        self.assertEqual(unread("from .x import deco"), ["deco"])
        self.assertEqual(unread("def deco(f):\n    return click.option('--x')(f)"), ["deco"])
        self.assertEqual(unread("", "@click.command()\n@click.option(*names)"),
                         ["click.option(*names)"])

    def test_options_with_default_names(self):
        item = one("import click\n@click.command()\n@click.version_option('1.0')\n"
                   "@click.confirmation_option('--sure')\n@click.password_option()\n"
                   "def f(): pass\n")
        self.assertEqual([p["declarations"] for p in item.details["parameters"]],
                         [["--version"], ["--sure"], ["--password"]])
        self.assertNotIn("parameters", item.missing)


class EnvironmentTest(unittest.TestCase):
    def test_every_use(self):
        items = find('''import os
from os import environ as env, getenv

KEY = "FROM_CONSTANT"
os.environ["W"] = "1"

def f(name):
    a = os.environ.get("R", "dflt")
    b = getenv(key="G", default=None)
    c = env[KEY]
    del env["D"]
    env.pop("P"); env.setdefault("S", "x")
    return "C" in os.environ, os.environ[name], os.environ.copy()
''')
        self.assertEqual([(i.name, i.details["access"], i.details["default"], i.owner)
                          for i in items], [
            ("W", "write", None, None), ("R", "read", "'dflt'", 0), ("G", "read", "None", 0),
            ("FROM_CONSTANT", "read", None, 0), ("D", "delete", None, 0),
            ("P", "delete", None, 0), ("S", "write", "'x'", 0),
            ("C", "check", None, 0), ("<dynamic>", "read", None, 0)])
        self.assertEqual(items[-1].missing, ["tests", "name"])
        self.assertEqual(items[-1].details["expression"], "name")

    def test_unrelated_names(self):
        self.assertEqual(find("environ = {}\nenviron['A']\ngetenv('B')\n"
                              "import os\nos.path.get('C')\n"), [])

    def test_names_follow_python_scopes(self):
        def found(source):
            return [i.name for i in find(source)]

        use = "os.getenv('A')"
        self.assertEqual(found(f"import os\ndef f(os): return {use}\n"), [])
        self.assertEqual(found(f"import os\ndef f():\n    os = x()\n    {use}\n"), [])
        self.assertEqual(found(f"import os\ng = lambda os: {use}\n"), [])
        self.assertEqual(found(f"import os\ng = [{use} for os in y]\n"), [])
        self.assertEqual(found(f"def f():\n    import os\ndef g(): {use}\n"), [])
        self.assertEqual(found(f"import os\nos = x()\n{use}\n"), [])
        self.assertEqual(found(f"class C:\n    import os\n    def f(self): {use}\n"), [])
        for source in (f"def f():\n    import os\n    def g(): return {use}\n",
                       f"import os\ndef f(os): pass\ndef g(): {use}\n",
                       f"import os\ndef f(os={use}): pass\n",
                       f"class C:\n    import os\n    a = {use}\n",
                       f"def f():\n    global os\n    import os\ndef g(): {use}\n",
                       f"def f():\n    os = None\n    def g():\n        nonlocal os\n"
                       f"        import os\n    {use}\n",
                       f"try:\n    import os\nexcept ImportError:\n    os = None\n{use}\n"):
            with self.subTest(source):
                self.assertEqual(found(source), ["A"])
        self.assertEqual(found("import os\nN = 'A'\ndef f(N): os.getenv(N)\n"), ["<dynamic>"])
        self.assertEqual(found("import os\ndef f():\n    n = 'A'\n    os.getenv(n)\n"), ["A"])

    def test_only_click_calls_declare_click_variables(self):
        self.assertEqual(find("import click\nregister(envvar='A', auto_envvar_prefix='B')\n"), [])
        items = find("""import click
click.Option(["--a"], envvar="A")

@click.group()
def cli(): pass

cli.main(auto_envvar_prefix="M")
click.Context(cli, auto_envvar_prefix="C")
runner.invoke(cli, [], auto_envvar_prefix="R")
runner.invoke(other, [], auto_envvar_prefix="X")
made = click.Group("made")
made(auto_envvar_prefix="G")
""")
        self.assertEqual([i.name for i in items], ["A", "cli", "M_*", "C_*", "R_*", "G_*"])

    def test_prefix_in_context_settings(self):
        items = find("""import click
SHARED = dict(auto_envvar_prefix="S")

@click.command(context_settings=SHARED)
def a(): pass

@click.command(context_settings=SHARED)
def b(): pass

@click.command(context_settings={"auto_envvar_prefix": "D"})
def c(): pass

other = dict(auto_envvar_prefix="NO")
""")
        self.assertEqual([(i.name, i.start_line) for i in items if i.type == "environment"],
                         [("S_*", 2), ("D_*", 10)])

    def test_a_command_defined_twice_is_still_one(self):
        items = find("import click\n@click.command()\ndef c(): pass\n"
                     "@click.command()\ndef c(): pass\nc(auto_envvar_prefix='P')\n")
        self.assertEqual([i.name for i in items], ["c", "c", "P_*"])

    def test_click_variables(self):
        items = find('''import click

@click.command()
@click.option("--a", envvar="A")
@click.option("--b", envvar=["B1", "B2"])
@click.option("--c", envvar=None)
def f(): pass

f(auto_envvar_prefix="APP")
''')
        self.assertEqual([(i.name, i.details["access"], i.owner) for i in items[1:]],
                         [("A", "click-option", 0), ("B1", "click-option", 0),
                          ("B2", "click-option", 0), ("APP_*", "click-prefix", None)])


class SqlTableTest(unittest.TestCase):
    def setUp(self):
        try:
            load_language("sql")
        except OptionalLanguageError:
            self.skipTest("optional parsers not installed")

    def test_tables_and_views(self):
        parsed = parse_code('''CREATE TABLE app."User" (
  id int PRIMARY KEY,
  org int
    NOT NULL,
  FOREIGN KEY (org) REFERENCES orgs (id)
);
CREATE VIEW v AS SELECT 1;
CREATE TABLE c AS SELECT 1;
SELECT 1;
''', "sql")
        table, view, copy = (parsed.tables[i] for i in range(3))
        self.assertEqual(parsed.definitions[0][0], "app.User")
        self.assertEqual(table.columns, [{"name": "id", "definition": "int PRIMARY KEY"},
                                         {"name": "org", "definition": "int\n    NOT NULL"}])
        self.assertEqual(table.constraints, "FOREIGN KEY (org) REFERENCES orgs (id)")
        self.assertEqual([t.complete for t in (table, view, copy)], [True, False, False])
        self.assertEqual([t.type for t in (table, view, copy)], ["table", "view", "table"])
        self.assertNotIn(3, parsed.tables)

    def test_text_in_quotes_is_kept_as_written(self):
        table = parse_code("CREATE TABLE t (a text DEFAULT 'x  y');", "sql").tables[0]
        self.assertEqual(table.columns[0]["definition"], "text DEFAULT 'x  y'")

    def test_unread_part_makes_the_columns_uncertain(self):
        parsed = parse_code("CREATE TABLE t (id int, ??? broken ((, x int);", "sql")
        self.assertFalse(any(t.complete for t in parsed.tables.values()))


if __name__ == "__main__":
    unittest.main()
