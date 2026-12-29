"""Questions to stored releases, and the MCP server that passes them on."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path[:0] = [ROOT, os.path.dirname(__file__)]

from test_facts import CODE, Released

from reqkb import facts
from reqkb.atoms import SnapshotError
from reqkb.cli import main
from reqkb.releases import Release, Store

MCP = importlib.util.find_spec("mcp") is not None


def ids(found: dict) -> list[str]:
    return [item["id"] for item in found["items"]]


class Answers(Released):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.release = Release(cls.rows)

    def test_every_answer_says_which_release(self):
        for answer in (self.release.find("posts"), self.release.chain("GET /posts"),
                       self.release.impact("app/store.py"), self.release.evidence("table:post"),
                       self.release.impact("nowhere")):
            self.assertEqual((answer["system"], answer["release"], answer["commit"]),
                             ("shop", "1.0", self.released))
            self.assertEqual(answer["not_told"], {"file": 1, "language": 1, "map": 1})

    def test_from_an_endpoint_down(self):
        answer = self.release.chain("GET /posts")
        self.assertEqual(ids(answer["steps"])[0], "implementation:app/views.py::posts")
        step = next(s for s in answer["steps"]["items"] if s["id"] == CODE + "load")
        self.assertEqual((step["from"], step["basis"]), ("implementation:app/views.py::posts", "certain"))
        tables = {t["id"]: [how["type"] for how in t["how"]] for t in answer["tables"]["items"]}
        self.assertEqual(tables["table:post"], ["reads"])
        self.assertEqual(tables["table:log"], ["writes"])

    def test_from_a_function_or_table_up(self):
        for what in ("app/store.py:load", "load", CODE + "load"):
            answer = self.release.chain(what)
            self.assertIn("endpoint:GET /posts", ids(answer["entries"]))
            self.assertIn("table:post", ids(answer["tables"]))
        self.assertEqual(set(ids(self.release.chain("Post")["candidates"])),  # the model or its table
                         {"table:post", "implementation:app/models.py::Post"})
        answer = self.release.chain("post")
        self.assertEqual(answer["thing"]["id"], "table:post")
        self.assertIn("endpoint:GET /posts", ids(answer["entries"]))
        self.assertNotIn("endpoint:GET /ping", ids(answer["entries"]))
        self.assertIn(CODE + "load", ids(answer["code"]))

    def test_what_a_change_touches(self):
        answer = self.release.impact("app/store.py:load")
        self.assertEqual({r["from"] for r in answer["used_by"]["items"]}, {
            "implementation:app/views.py::posts", "implementation:app/tools.py::tool",
            "implementation:app/tools.py::tool@2"})
        self.assertEqual(ids(answer["requirements"]), ["requirement:PRD-1"])
        self.assertIn("endpoint:GET /posts", ids(answer["entries"]))
        self.assertTrue(answer["analysed"])
        # Its own functions are no users of a file; those of the model are.
        answer = self.release.impact("app/apart.py")
        self.assertEqual(answer["used_by"]["total"], 0)
        answer = self.release.impact("app/models.py")
        self.assertIn("table:post", answer["tables"]["items"])
        self.assertIn("endpoint:GET /posts", ids(answer["entries"]))
        self.assertIn("endpoint:GET /posts", ids(self.release.impact("app/views.py")["entries"]))

    def test_a_file_not_analysed_is_not_said_to_be_unused(self):
        answer = self.release.impact("lib/Main.java")
        self.assertFalse(answer["analysed"])
        self.assertEqual(answer["unknown"]["items"][0]["reason"], "file")
        self.assertIn("没有分析过", answer["note"])

    def test_a_requirement(self):
        answer = self.release.impact("prd-1")
        self.assertEqual(ids(answer["code"]), [CODE + "load"])
        self.assertEqual(ids(answer["tables"]), ["table:post"])
        self.assertEqual(answer["entries"]["total"], 0)
        self.assertIn("endpoint:GET /posts", ids(answer["passed"]))
        self.assertEqual(answer["capability"][0]["id"], "capability:blog")
        self.assertEqual(answer["related"]["items"][0]["from"], "requirement:PRD-2")
        answer = self.release.impact("PRD-2")
        self.assertEqual(ids(answer["entries"]), ["endpoint:GET /posts"])
        self.assertNotIn("endpoint:GET /posts", ids(answer["passed"]))
        self.assertEqual(ids(self.release.impact("capability:blog")["requirements"]),
                         ["requirement:PRD-1", "requirement:PRD-2"])

    def test_evidence_has_every_relation_with_its_places(self):
        answer = self.release.evidence(CODE + "load")
        self.assertEqual(answer["to"]["reads"]["items"], [
            {"id": "table:post", "at": ["app/store.py:6"], "basis": "certain"}])
        self.assertEqual(set(answer["by"]), {"calls", "changed", "uses"})
        self.assertEqual(sum(found["total"] for found in (*answer["to"].values(), *answer["by"].values())),
                         sum(CODE + "load" in (r.get("from"), r.get("to")) for r in self.rows if "to" in r))

    def test_finding_by_words(self):
        answer = self.release.find("limit posts nonsense")
        self.assertEqual(answer["found"]["items"][0]["id"], "requirement:PRD-1")
        self.assertEqual(answer["absent"], ["nonsense"])
        self.assertEqual({t["type"] for t in self.release.find("load", "code")["found"]["items"]}, {"code"})
        self.assertEqual(self.release.find("nonsense")["found"], {"total": 0, "items": []})

    def test_what_is_not_clear(self):
        answer = self.release.impact("app/tools.py:tool")
        self.assertEqual((answer["kind"], answer["candidates"]["total"]), ("unclear", 2))
        self.assertEqual(self.release.chain("nowhere")["kind"], "none")
        for wrong in (lambda: self.release.chain("app/store.py"), lambda: self.release.impact(" "),
                      lambda: self.release.find("posts", limit=0), lambda: self.release.find("posts", "page"),
                      lambda: self.release.impact("x" * 501)):
            self.assertRaises(SnapshotError, wrong)

    def test_lists_are_cut_but_counted(self):
        answer = self.release.impact("app/store.py:load", limit=1)
        self.assertEqual((answer["used_by"]["total"], len(answer["used_by"]["items"])), (3, 1))


class Stored(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.store = Store(tmp.name)

    def put(self, system: str, release: str, date: str, *names: str, file: str = "") -> Path:
        rows = [{"type": "table", "id": f"table:{n}", "at": [], "basis": "certain", "name": n,
                 "model": "", "named_by_rule": False} for n in names]
        head = {"type": "header", "schema": facts.SCHEMA, "system": system, "release": release, "repo": "",
                "commit": "c" * 40, "commit_date": date, "languages": [], "counts": {"table": len(names)}}
        path = self.folder / (file or f"{system}/{release}.jsonl")
        path.parent.mkdir(exist_ok=True)
        path.write_text(facts.write([head, *rows]), encoding="utf-8")
        return path

    def test_the_latest_unless_named(self):
        self.assertRaisesRegex(SnapshotError, "还没有发布包", self.store.open)
        self.put("shop", "1.10", "2027-01-02", "new")
        self.put("shop", "1.9", "2027-01-01", "old")
        self.assertEqual(self.store.open().head["release"], "1.10")
        old = self.store.open("shop", "1.9")
        self.assertEqual((old.head["latest"], old.chain("old")["kind"]), (False, "table"))
        self.assertEqual([(r["release"], r["latest"]) for r in self.store.releases()["releases"]],
                         [("1.10", True), ("1.9", False)])
        # A new file counts at once, and what was the latest is not any more.
        self.put("shop", "2.0", "2027-01-03", "newest")
        self.assertEqual(self.store.open().head["release"], "2.0")
        self.assertFalse(self.store.open("shop", "1.10").head["latest"])

    def test_what_has_to_be_named(self):
        self.put("shop", "1", "2027-01-01")
        self.put("shop", "2", "2027-01-01")
        self.assertRaisesRegex(SnapshotError, "1、2", self.store.open)
        self.assertEqual(self.store.open(release="2").head["release"], "2")
        self.assertRaisesRegex(SnapshotError, "没有版本 3", self.store.open, "shop", "3")
        self.put("bank", "1", "2027-01-01")
        self.assertRaisesRegex(SnapshotError, "bank、shop", self.store.open)
        self.assertRaisesRegex(SnapshotError, "没有系统 other", self.store.open, "other")
        self.assertEqual(len(self.store.releases("bank")["releases"]), 1)

    def test_files_that_cannot_be_used(self):
        self.put("shop", "1", "2027-01-01", "a", "b")
        (self.folder / "notes.jsonl").write_text("{}\n")
        (self.folder / "next.jsonl").write_text('{"type":"header","schema":"reqkb.facts/2"}\n')
        (self.folder / "broken.jsonl").write_bytes(b"\xff\n")
        self.assertEqual(self.store.open().head["release"], "1")  # the others do no harm
        self.assertEqual({p["file"] for p in self.store.releases()["problems"]},
                         {"notes.jsonl", "next.jsonl", "broken.jsonl"})
        self.put("shop", "1", "2027-01-01", file="copy.jsonl")
        self.assertRaisesRegex(SnapshotError, "几个发布包", self.store.open)
        self.assertEqual(len(self.store.releases()["problems"]), 4)

    def test_half_a_file_is_refused(self):
        path = self.put("shop", "1", "2027-01-01", "a", "b")
        path.write_text("".join(path.read_text().splitlines(keepends=True)[:-1]))
        self.assertRaisesRegex(SnapshotError, "不完整", self.store.open)

    def test_no_folder(self):
        self.assertRaises(SnapshotError, Store, str(self.folder / "nowhere"))


class WithoutThePackage(unittest.TestCase):
    def test_it_says_what_to_install(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(err), \
                mock.patch.dict(sys.modules, {"reqkb.mcpserver": None, "mcp": None}):
            self.assertEqual(main(["mcp", "--store", folder]), 1)
        self.assertIn("reqkb[mcp]", err.getvalue())


@unittest.skipUnless(MCP, "the optional package mcp is not installed")
class Server(Released):
    """Through the command, with the client of the same package."""

    def ask(self, *calls: tuple[str, dict]):
        import asyncio

        from mcp import Client, StdioServerParameters

        async def talk():
            command = StdioServerParameters(command=sys.executable, args=[
                "-m", "reqkb", "mcp", "--store", str(self.tmp)], env={**os.environ, "PYTHONPATH": ROOT})
            async with Client(command) as client:
                tools = (await client.list_tools()).tools
                return tools, [await client.call_tool(name, given) for name, given in calls]

        return asyncio.run(talk())

    def test_the_tools(self):
        tools, (releases, chain, wrong, bad) = self.ask(
            ("releases", {}), ("chain", {"what": "GET /posts"}),
            ("chain", {"what": "GET /posts", "release": "9"}), ("chain", {"what": "load", "limit": 0}))
        self.assertEqual({t.name for t in tools}, {"releases", "find", "chain", "impact", "evidence"})
        self.assertTrue(all(t.annotations.read_only_hint and t.description for t in tools))
        self.assertEqual(releases.structured_content["releases"][0]["release"], "1.0")
        self.assertEqual(chain.structured_content, Release(self.rows).chain("GET /posts"))
        self.assertEqual(json.loads(chain.content[0].text), chain.structured_content)
        self.assertTrue(wrong.is_error and bad.is_error)
        self.assertIn("没有版本 9", wrong.content[0].text)


if __name__ == "__main__":
    unittest.main()
