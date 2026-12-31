"""The facts of a release: what is in them, and that they stay the same."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_affected import MODELS, STORE, VIEWS
from test_trace import Repo

from reqkb.atoms import Snapshot
from reqkb.cli import main

MAP = {"capabilities": [{"id": "blog", "name": "Blog", "about": "posts"}],
       "requirements": {
           "PRD-1": {"capability": "blog", "goal": "Keep the page short", "source": "docs/1.md"},
           "PRD-2": {"capability": "blog", "goal": "Show the posts", "source": "docs/2.md",
                     "relations": [{"to": "PRD-1", "why": "shows what it limits", "lines": [2]},
                                   {"to": "PRD-1", "why": "not in that line", "lines": [1]}]}}}
CODE = "implementation:app/store.py::"


class Released(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.root = cls.tmp / "shop"
        cls.root.mkdir()
        cls.repo = repo = Repo(cls.root)
        repo.commit("start", {
            "app/models.py": MODELS, "app/store.py": STORE, "app/views.py": VIEWS,
            "app/tools.py": "from app.store import load\n\n\ndef tool():\n    return load()\n\n\n"
                            "def tool():\n    return load() or handler[load]()\n",
            "app/apart.py": "def low():\n    return 1\n\n\ndef high():\n    return low()\n\n\nhigh()\n",
            "tests/test_store.py": "from app.store import load\n\ndef test_load():\n    load()\n",
            "lib/Main.java": "class Main {}\n"})
        repo.commit("PRD-1 limit posts", {
            "app/store.py": STORE.replace("Post.query.all()", "Post.query.limit(9).all()"),
            "docs/1.md": "# PRD-1\n"})
        repo.commit("PRD-2 list posts", {
            "app/views.py": VIEWS.replace("return load()", "return list(load())"),
            "docs/2.md": "# PRD-2\nShows what PRD-1 limits.\n"})
        cls.released = repo.commit("the map", {"reqkb.json": json.dumps(MAP)})
        cls.text = cls.export(cls.released)
        cls.rows = [json.loads(line) for line in cls.text.splitlines()]
        cls.things = {row["id"]: row for row in cls.rows if "id" in row}
        cls.relations = {(r["type"], r["from"], r["to"]): r for r in cls.rows if "to" in r}

    @classmethod
    def export(cls, commit: str, *more: str) -> str:
        out = cls.tmp / "facts.jsonl"
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(["export", "--system", "shop", "--release", "1.0", "--commit", commit,
                         "--repo", str(cls.root), "--out", str(out), *more])
        assert code == 0, code
        return out.read_text(encoding="utf-8")

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()


class Facts(Released):
    def test_the_header(self):
        head = self.rows[0]
        self.assertEqual({k: head[k] for k in ("schema", "system", "release", "commit")}, {
            "schema": "reqkb.facts/1", "system": "shop", "release": "1.0", "commit": self.released})
        self.assertEqual(sum(head["counts"].values()), len(self.rows) - 1)

    def test_every_relation_leads_to_something_there(self):
        self.assertEqual(len(self.things), sum("id" in row for row in self.rows))
        for row in self.rows[1:]:
            for end in ("from", "to"):
                if end in row:
                    self.assertIn(row[end], self.things)
            self.assertIn(row["basis"], ("certain", "possible", "unknown", "unconfirmed"))
            self.assertIsInstance(row["at"], list)

    def test_from_an_endpoint_to_its_tables(self):
        self.assertEqual(self.things["endpoint:GET /posts"]["at"], ["app/views.py:6"])
        run = self.relations["runs", "endpoint:GET /posts", "implementation:app/views.py::posts"]
        self.assertEqual((run["way"], run["basis"]), ("handler", "certain"))
        self.assertIn(("calls", "implementation:app/views.py::posts", CODE + "load"), self.relations)
        self.assertEqual(self.relations["reads", CODE + "load", "table:post"]["at"], ["app/store.py:6"])
        self.assertIn(("reads", "endpoint:GET /posts", "table:post"), self.relations)
        self.assertIn(("writes", "endpoint:GET /posts", "table:log"), self.relations)
        self.assertNotIn(("reads", "endpoint:GET /ping", "table:post"), self.relations)

    def test_ids_are_those_of_the_index(self):
        with Snapshot(str(self.root / ".reqkb" / "atoms.sqlite")) as snapshot:
            for name, thing in self.things.items():
                if thing["type"] == "code":
                    self.assertEqual(snapshot.atom(name)["qualname"], thing["name"])
        # The second of a name is its own, with its own uses.
        used = {start: r["at"] for (kind, start, end), r in self.relations.items()
                if kind == "uses" and end == CODE + "load"}
        self.assertEqual(used, {"implementation:app/tools.py::tool": ["app/tools.py:5"],
                                "implementation:app/tools.py::tool@2": ["app/tools.py:9"]})

    def test_uses_in_one_file_that_no_endpoint_leads_to(self):
        low, high = (f"implementation:app/apart.py::{name}" for name in ("low", "high"))
        self.assertEqual(self.relations["uses", high, low]["at"], ["app/apart.py:6"])

    def test_requirements(self):
        entry = self.things["requirement:PRD-1"]
        self.assertEqual(entry["goal"], {"text": "Keep the page short", "source": "docs/1.md",
                                         "basis": "unconfirmed"})
        changed = {end for kind, start, end in self.relations
                   if (kind, start) == ("changed", "requirement:PRD-1")}
        self.assertEqual(changed, {"file:app/store.py", "file:docs/1.md", CODE + "load", "table:post"})
        self.assertIn(("changed", "requirement:PRD-2", "endpoint:GET /posts"), self.relations)
        link = self.relations["relates_to", "requirement:PRD-2", "requirement:PRD-1"]
        self.assertEqual((link["at"], link["basis"]), (["docs/2.md:2"], "unconfirmed"))
        self.assertEqual(self.things["capability:blog"]["basis"], "unconfirmed")

    def test_what_is_not_known_is_said(self):
        unknown = {(r["reason"], *r["at"]) for r in self.rows if r["type"] == "unknown"}
        self.assertEqual(unknown, {("file", "lib/Main.java"), ("map",), ("language",)})

    def test_neither_tests_nor_source_code(self):
        self.assertFalse([name for name in self.things if "tests/" in name])
        self.assertNotIn("return load()", self.text)

    def test_only_what_was_released(self):
        self.addCleanup(self.repo.git, "checkout", "-q", "-f", "main")
        (self.root / "reqkb.json").write_text("{", encoding="utf-8")  # an edit not committed
        self.assertEqual(self.export(self.released), self.text)
        self.repo.git("checkout", "-q", "-f", "-b", "later")
        self.repo.commit("PRD-3 more", {"app/store.py": STORE + "\n\ndef later():\n    pass\n"})
        self.assertEqual(self.export(self.released), self.text)
        self.assertEqual(self.export(self.released, "--db", str(self.tmp / "new" / "a.sqlite")),
                         self.text)
        self.assertIn("requirement:PRD-3", self.export("HEAD"))

    def test_half_a_history_is_refused(self):
        shallow = self.tmp / "shallow"
        self.repo.git("clone", "-q", "--depth", "1", self.root.as_uri(), str(shallow))
        out = self.tmp / "none.jsonl"
        code, _, err = self.run_cli("export", "--system", "shop", "--release", "1", "--commit", "HEAD",
                                    "--repo", str(shallow), "--out", str(out))
        self.assertEqual((code, out.exists()), (1, False))
        self.assertIn("浅克隆", err)

    def test_a_name_must_be_given(self):
        code, _, err = self.run_cli("export", "--system", " ", "--release", "1", "--commit", "HEAD",
                                    "--repo", str(self.root), "--out", str(self.tmp / "none.jsonl"))
        self.assertEqual(code, 1)
        self.assertIn("系统名", err)


class Entries(unittest.TestCase):
    def test_one_address_in_two_files_and_what_is_no_endpoint(self):
        app = ("from flask import Blueprint\nbp = Blueprint('{0}', __name__)\n\n\n"
               "@bp.get('/same')\ndef {0}():\n    return 1\n")
        with tempfile.TemporaryDirectory() as tmp:
            Repo(Path(tmp)).commit("#12 start", {
                "a.py": app.format("a"), "b.py": app.format("b"),
                "tasks.py": "from celery import shared_task\n\n\n@shared_task\ndef send():\n    pass\n"})
            out = Path(tmp) / "facts.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                main(["export", "--system", "s", "--release", "1", "--commit", "HEAD", "--id", r"#\d+",
                      "--repo", tmp, "--out", str(out)])
            rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["id"] for r in rows if r.get("type") in ("entry", "requirement")], [
            "endpoint:GET /same@a.py", "endpoint:GET /same@b.py", "task:tasks.send", "requirement:#12"])


@unittest.skipUnless(importlib.util.find_spec("tree_sitter"), "needs the optional parsers")
class Scripts(unittest.TestCase):
    def test_code_without_a_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            Repo(root).commit("start", {
                "package.json": '{"scripts": {"start": "node src/main.js", "old": "node src/old.js"}, "dependencies": {"express": "4"}}',
                "src/main.js": "const express = require('express');\nconst { db } = require('./db');\n"
                               "const app = express();\n"
                               "app.get('/a', (req, res) => { db.query('SELECT * FROM a'); });\n"
                               "app.get('/b', (req, res) => { db.query('SELECT * FROM b'); });\n"
                               "app.listen(1);\n",
                "src/old.js": "const { db } = require('./db');\ndb.query('DELETE FROM old');\n",
                "src/db.js": "const { Pool } = require('pg');\nexports.db = new Pool();\n"})
            out = root / "facts.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                main(["export", "--system", "s", "--release", "1", "--commit", "HEAD", "--repo", tmp,
                      "--language", "javascript", "--out", str(out)])
            rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
            with Snapshot(str(root / ".reqkb" / "atoms.sqlite")) as snapshot:
                for row in rows:
                    if row["type"] == "code" and row["id"].startswith("implementation:"):
                        self.assertIsNotNone(snapshot.atom(row["id"]), row["id"])
        runs = {r["from"]: r["to"] for r in rows if r["type"] == "runs"}
        reads = {(r["from"], r["to"]) for r in rows if r["type"] == "reads"}
        first, second = runs["endpoint:GET /a"], runs["endpoint:GET /b"]
        self.assertTrue(first.startswith("unnamed:src/main.js::") and second == first + "@2", (first, second))
        self.assertIn((first, "table:a"), reads)
        self.assertNotIn((first, "table:b"), reads)
        self.assertIn(("implementation:src/old.js::<module>", "table:old"),
                      {(r["from"], r["to"]) for r in rows if r["type"] == "writes"})


class Answers(Released):
    """The other questions answered as JSON name the commit as well."""

    def ask(self, *args: str) -> dict:
        db = str(self.root / ".reqkb" / "atoms.sqlite")
        self.export(self.released)
        code, out, _ = self.run_cli(*args, "--json", "--db", db)
        answer = json.loads(out)
        self.assertEqual(answer["commit"], self.released)
        return answer | {"code": code}

    def test_chain(self):
        for query in ("/posts", "post", "load", "nothing"):
            self.ask("chain", query, "--repo", str(self.root))

    def test_find(self):
        found = self.ask("find", "--q", "load")["found"]
        self.assertIn(CODE + "load", [f["id"] for f in found])
        self.assertEqual(found[0]["status"]["state"], "unverified")

    def test_evidence(self):
        answer = self.ask("evidence", "--q", "load")
        self.assertEqual((answer["code"], answer["kind"], answer["subject"][0]["id"]),
                         (0, "evidence", CODE + "load"))
        answer = self.ask("evidence", "--q", "tool")
        self.assertEqual((answer["code"], answer["kind"], len(answer["candidates"])), (2, "unclear", 2))

    def test_pending(self):
        self.assertEqual(list(self.ask("pending", "--reason", "untested")["found"]), ["untested"])


@unittest.skipUnless(importlib.util.find_spec("tree_sitter_typescript"), "needs the parsers")
class PagesApi(unittest.TestCase):
    def test_a_function_that_asks_for_the_method_is_the_handler(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            commit = repo.commit("start", {
                "reqkb.json": '{"languages": ["typescript"]}',
                "package.json": '{"dependencies": {"next": "14"}}',
                "pages/api/links.ts": "export default async function links(req, res) {\n"
                                      "  const user = await verify(req);\n"
                                      "  if (req.method === \"GET\") {\n    return res.json(user);\n  }\n}\n\n"
                                      "async function verify(req) {\n  return req.user;\n}\n"})
            out = Path(tmp) / "facts.jsonl"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["export", "--system", "links", "--release", "1", "--commit", commit,
                                       "--repo", tmp, "--out", str(out)]), 0)
            runs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
            runs = [(r["from"], r["way"]) for r in runs if r.get("type") == "runs"]
        self.assertEqual(runs, [("endpoint:GET /api/links", "handler")])


if __name__ == "__main__":
    unittest.main()
