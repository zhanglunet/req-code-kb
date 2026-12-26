"""Optional JavaScript, Bash and SQL indexing through the usual CLI."""

import contextlib
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from test_trace import Repo

from reqkb.cli import main as cli_main
from reqkb.graph import CallGraph
from reqkb.parse import parse_repo
from reqkb.retrieve import TfIdfIndex, build_context


HAS_PARSERS = all(find_spec(name) is not None for name in (
    "tree_sitter", "tree_sitter_javascript", "tree_sitter_bash", "tree_sitter_sql",
))


class MultilangTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.req = self.root / "mixed.md"
        self.req.write_text(
            "# Mixed repository\n\n"
            "Inspect `WidgetRegistry.get`, `setup_widgets`, `refresh_widgets` "
            "and `widget_records`.\n",
            encoding="utf-8",
        )
        sources = {
            "plain.py": "def readWidget():\n    return 'unrelated'\n",
            "widget.mjs": (
                "import { readWidget } from './reader.mjs';\n"
                "export class WidgetRegistry {\n"
                "  get() { return readWidget(); }\n"
                "}\n"
            ),
            "reader.mjs": "export const readWidget = () => 1;\n",
            "bundle.min.js": "function bundled() {}\n",
            "widget.sh": (
                "## Shell comment, not a Markdown heading\n"
                "source './helpers.sh'\n"
                "setup_widgets() {\n"
                "  log_widgets\n"
                "}\n"
                "log_widgets() { echo OK; }\n"
            ),
            "widget.sql": (
                "CREATE TABLE widget_records (id INTEGER);\n"
                "CREATE FUNCTION calculate_total(i INTEGER) RETURNS INTEGER "
                "LANGUAGE SQL AS $$ SELECT i + 1; $$;\n"
                "CREATE PROCEDURE refresh_widgets() LANGUAGE SQL "
                "AS $$ SELECT calculate_total(1); $$;\n"
                "INSERT INTO widget_records VALUES (1);\n"
            ),
            "broken.sql": "CREATE TABLE /* missing declaration\n",
            "guide.md": "## Widget guide\n\nUse the widget tools.\n",
        }
        for name, content in sources.items():
            (self.repo / name).write_text(content, encoding="utf-8")

    def run_cli(self, *args, no_site=False):
        return subprocess.run(
            [sys.executable, *(["-S"] if no_site else []), "-m", "reqkb", *args],
            cwd=ROOT,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            capture_output=True, text=True,
        )

    def test_python_remains_the_default_without_dependencies(self):
        self.assertEqual(list(parse_repo(str(self.repo))), ["guide.md", "plain.py"])
        kb = self.root / "default"
        result = self.run_cli(
            "build", "--repo", str(self.repo), "--req", str(self.req),
            "--kb", str(kb), "--yes", no_site=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("bash: 1", result.stderr)
        self.assertIn("javascript: 2", result.stderr)
        self.assertIn("sql: 2", result.stderr)
        self.assertIn("--language bash --language javascript --language sql", result.stderr)
        self.assertIn("requirements-treesitter.txt", result.stderr)
        page = (kb / "requirements/mixed.md").read_text(encoding="utf-8")
        self.assertNotIn("widget.sh", page)
        self.assertNotIn("widget.sql", page)
        checked = self.run_cli(
            "eval", "--repo", str(self.repo), "--req", str(self.req),
            "--expected", "guide.md", "--core", "guide.md", "--min-recall", "1",
            no_site=True,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("sql: 2", checked.stderr)

    def test_missing_optional_parser_explains_indexing_impact(self):
        kb = self.root / "missing"
        result = self.run_cli(
            "build", "--repo", str(self.repo), "--req", str(self.req),
            "--kb", str(kb), "--language", "sql", "--yes",
            no_site=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(".sql", result.stderr)
        self.assertIn("will be skipped", result.stderr)
        self.assertIn("requirements-treesitter.txt", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(kb.exists())

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_sql_snippets_include_the_matching_statement(self):
        path = self.repo / "queries.sql"
        relevant = "SELECT id FROM orders WHERE fulfillment_status = 'queued';"
        path.write_text(
            "CREATE TABLE orders (id INTEGER, fulfillment_status TEXT);\n"
            "SELECT id FROM jobs;\n"
            "SELECT id FROM branches;\n"
            "SELECT id FROM labels;\n"
            f"{relevant}\n"
            "SELECT id FROM users;\n",
            encoding="utf-8",
        )
        files = parse_repo(str(self.repo), languages=("sql",))
        context = build_context(
            files, "query", "Find `orders` queries filtering by `fulfillment_status`."
        )
        entry = next(entry for entry in context.files if entry["path"] == path.name)
        self.assertIn(relevant, [symbol["snippet"] for symbol in entry["symbols"]])

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_mixed_repository_keeps_code_symbols_and_edges(self):
        files = parse_repo(str(self.repo), languages=("javascript", "bash", "sql"))
        self.assertNotIn("bundle.min.js", files)
        self.assertEqual(files["widget.mjs"].imports, ["./reader.mjs"])
        self.assertEqual(files["widget.sh"].imports, ["./helpers.sh"])
        self.assertEqual(files["widget.sql"].symbols["widget_records"], 1)
        self.assertEqual(files["widget.sql"].snippet("statement_4_1"),
                         (4, 4, "INSERT INTO widget_records VALUES (1);"))
        self.assertTrue(files["broken.sql"].is_code)

        graph = CallGraph(files)
        self.assertEqual(graph.callees(("widget.mjs", "WidgetRegistry.get")),
                         {("reader.mjs", "readWidget")})
        self.assertEqual(graph.callees(("widget.sh", "setup_widgets")),
                         {("widget.sh", "log_widgets")})
        self.assertEqual(graph.callees(("widget.sql", "refresh_widgets")),
                         {("widget.sql", "calculate_total")})
        self.assertEqual(
            files["widget.sh"].snippet("setup_widgets"),
            (3, 5, "setup_widgets() {\n  log_widgets\n}"),
        )
        index = TfIdfIndex(files)
        self.assertEqual(index.section_cosine(index.vector(["shell"]), "widget.sh"),
                         (0.0, None))

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_sql_graph_folds_unquoted_names_and_keeps_quoted_case(self):
        (self.repo / "case.sql").write_text(
            "CREATE FUNCTION Calc(i INTEGER) RETURNS INTEGER "
            "LANGUAGE SQL AS $$ SELECT i; $$;\n"
            'CREATE FUNCTION "CaLc"(i INTEGER) RETURNS INTEGER '
            "LANGUAGE SQL AS $$ SELECT i; $$;\n"
            "SELECT CALC(1);\n"
            'SELECT "CaLc"(1);\n'
            'SELECT "CALC"(1);\n',
            encoding="utf-8",
        )
        files = parse_repo(str(self.repo), languages=("sql",))
        graph = CallGraph(files)
        self.assertEqual(graph.callees(("case.sql", "statement_3_1")), {("case.sql", "calc")})
        self.assertEqual(graph.callees(("case.sql", "statement_4_1")), {("case.sql", "CaLc")})
        self.assertEqual(graph.callees(("case.sql", "statement_5_1")), set())

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_sql_requirement_seeds_follow_identifier_case(self):
        (self.repo / "plain-schema.sql").write_text(
            "CREATE TABLE WidgetRecords (id INTEGER);\n", encoding="utf-8"
        )
        (self.repo / "quoted-schema.sql").write_text(
            'CREATE TABLE "WidgetRecords" (id INTEGER);\n', encoding="utf-8"
        )
        files = parse_repo(str(self.repo), languages=("sql",))
        for spelling, expected in (
            ("WidgetRecords", ["plain-schema.sql"]),
            ("WIDGETRECORDS", ["plain-schema.sql"]),
            ('"WidgetRecords"', ["quoted-schema.sql"]),
            ('"WIDGETRECORDS"', []),
        ):
            with self.subTest(spelling=spelling):
                ctx = build_context(files, "case", f"Find `{spelling}`.", level="vibe")
                self.assertEqual(ctx.file_paths(), expected)

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_sql_seeds_support_calls_and_backtick_quoted_names(self):
        (self.repo / "billing.sql").write_text(
            "CREATE FUNCTION billing_total(i INTEGER) RETURNS INTEGER "
            "LANGUAGE SQL AS $$ SELECT i; $$;\n",
            encoding="utf-8",
        )
        (self.repo / "quoted-schema.sql").write_text(
            "CREATE TABLE `WidgetRecords` (id INTEGER);\n", encoding="utf-8"
        )
        files = parse_repo(str(self.repo), languages=("sql",))
        for reference, expected in (
            ("`BILLING_TOTAL(42)`", ["billing.sql"]),
            ("`billing_total ()`", ["billing.sql"]),
            ("`` `WidgetRecords` ``", ["quoted-schema.sql"]),
            ("`` `WIDGETRECORDS` ``", []),
        ):
            with self.subTest(reference=reference):
                ctx = build_context(files, "case", f"Find {reference}.", level="vibe")
                self.assertEqual(ctx.file_paths(), expected)

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_sql_seed_preserves_quoted_schema_case(self):
        (self.repo / "sales-schema.sql").write_text(
            "CREATE TABLE Sales.WidgetRecords (id INTEGER);\n", encoding="utf-8"
        )
        (self.repo / "quoted-sales-schema.sql").write_text(
            'CREATE TABLE "Sales".WidgetRecords (id INTEGER);\n', encoding="utf-8"
        )
        files = parse_repo(str(self.repo), languages=("sql",))
        for reference, expected in (
            ("SALES.WidgetRecords", ["sales-schema.sql"]),
            ('"Sales".WidgetRecords', ["quoted-sales-schema.sql"]),
            ('"SALES".WidgetRecords', []),
        ):
            with self.subTest(reference=reference):
                ctx = build_context(files, "case", f"Find `{reference}`.", level="vibe")
                self.assertEqual(ctx.file_paths(), expected)

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_users_of_a_script_are_not_said_to_be_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            repo.commit("PRD-1 format", {
                "format.mjs": "export function format(x) { return x; }\n",
                **{f"job{n}.mjs": "import { format } from './format.mjs';\nformat(1);\n"
                   for n in range(5)}})
            for query in ("format.mjs", "format.mjs:format", "PRD-1"):
                with self.subTest(query):
                    ask = ("impact", query, "--repo", tmp, "--language", "javascript")
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        cli_main([*ask, "--json"])
                    answer = json.loads(out.getvalue())
                    self.assertFalse(answer.get("analysed"))
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        cli_main(ask)
                    self.assertIn("没有分析", out.getvalue())
                    self.assertNotIn("0 个文件", out.getvalue())
            self.assertEqual(answer["files"][0]["wrote"], ["format"])

    @unittest.skipUnless(HAS_PARSERS, "install requirements-treesitter.txt")
    def test_both_pipeline_entry_points_accept_optional_languages(self):
        languages = ("--language", "javascript", "--language", "bash", "--language", "sql")
        common = ("--repo", str(self.repo), "--req", str(self.req), *languages)
        kb = self.root / "kb"
        built = self.run_cli("build", *common, "--kb", str(kb), "--yes")
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertEqual(built.stderr, "")
        page = (kb / "requirements/mixed.md").read_text(encoding="utf-8")
        self.assertIn("`WidgetRegistry.get` (L3)", page)
        self.assertIn("`setup_widgets` (L3)", page)
        self.assertIn("`refresh_widgets` (L3)", page)
        checked = self.run_cli(
            "eval", *common, "--expected", "widget.mjs,widget.sh,widget.sql",
            "--core", "widget.sql", "--min-recall", "3",
        )
        self.assertEqual(checked.returncode, 0, checked.stderr + checked.stdout)


if __name__ == "__main__":
    unittest.main()
