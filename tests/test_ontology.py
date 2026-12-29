"""Business objects: from ontology/ to tables, code and requirements."""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import ontology
from reqkb.cli import main
from reqkb.releases import Release

# A made-up service around the tables of ontology-core's own example,
# examples/fictional-meeting (MIT). The labels and the aliases are ours.
STORE = '''"""Meeting data."""
import sqlite3

db = sqlite3.connect("meeting.db")


def open_decisions(meeting):
    return db.execute("SELECT id FROM decisions WHERE decided_in = ?", (meeting,)).fetchall()


def decide(decision, status):
    db.execute("UPDATE decisions SET status = ? WHERE id = ?", (status, decision))


def add_task(decision, person):
    db.execute("INSERT INTO tasks (decision, assigned_to) VALUES (?, ?)", (decision, person))


def person_name(person):
    return db.execute("SELECT name FROM people WHERE id = ?", (person,)).fetchone()


def agenda(meeting):
    return db.execute("SELECT title FROM agendas WHERE meeting = ?", (meeting,)).fetchall()
'''
WEB = '''from flask import Flask, request
from app import store

app = Flask(__name__)


@app.get("/meetings/<meeting>/decisions")
def decisions(meeting):
    return store.open_decisions(meeting)


@app.get("/meetings/<meeting>/agenda")
def agenda(meeting):
    return store.agenda(meeting)
'''
CONFIRM = '''

@app.post("/decisions/<decision>/confirm")
def confirm(decision):
    store.decide(decision, "decided")
    store.add_task(decision, request.form["person"])
    return store.person_name(request.form["person"])
'''
ONTOLOGY = {
    "manifest.json": {"namespace": "meeting", "core_version": "0.4.0", "owner": "example-meeting-team",
                      "data_scope": {"visibility": "participants_and_series_members"}},
    "model.json": {"entities": {
        "Agenda": {"extends": "core:Document", "relations": {"of_meeting": "core:Meeting", "has_topic": "Topic"}},
        "Topic": {"relations": {"discussed_in": "core:Meeting", "has_material": "core:Document"}}}},
    "mappings.json": {"mappings": {
        "Agenda": {"source": "example_db.agendas", "label": "议程"},
        "Topic": {"source": "example_db.topics", "label": "议题"},
        "core:Decision": {"table": "decisions", "label": "决定"},
        "core:Meeting": {"table": "meetings"},
        "core:Person": {"table": "people", "label": "人员"},
        "core:Task": {"table": "tasks", "label": "任务"}}},
    "aliases.json": {"aliases": {"待办": "Task", "Example Dept (old name)": "Example Department"}},
}


def files(parts: dict) -> dict[str, str]:
    return {f"ontology/{name}": json.dumps(content, ensure_ascii=False) for name, content in parts.items()}


class Case(unittest.TestCase):
    parts = ONTOLOGY

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "meeting"
        self.root.mkdir()
        self.repo = Repo(self.root)
        self.repo.commit("REQ-1 list decisions and agendas", {
            "app/__init__.py": "", "app/store.py": STORE.partition("\n\ndef decide")[0] + "\n\n"
            + STORE[STORE.index("\ndef agenda"):], "app/web.py": WEB})
        self.repo.commit("REQ-2 confirm a decision and hand out its task", {
            "app/store.py": STORE, "app/web.py": WEB + CONFIRM})
        if self.parts:
            self.repo.commit("describe the business objects", files(self.parts))

    def run_cli(self, *args: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([*args, "--repo", str(self.root)])
        return code, out.getvalue() + err.getvalue()

    def ask(self, query: str, *args: str) -> dict:
        return json.loads(self.run_cli("impact", query, "--json", *args)[1])


class Objects(Case):
    def test_from_a_business_name_to_code_and_requirements(self):
        answer = self.ask("决定")
        self.assertEqual((answer["kind"], answer["type"], answer["table"]["name"]),
                         ("object", "core:Decision", "decisions"))
        self.assertEqual([(c["name"], c["how"], c["requirements"]) for c in answer["code"]],
                         [("open_decisions", ["read"], ["REQ-1"]), ("decide", ["write"], ["REQ-2"])][::-1])
        self.assertEqual({r["url"]: r["how"] for r in answer["table"]["routes"]}, {
            "/meetings/<meeting>/decisions": ["read"], "/decisions/<decision>/confirm": ["write"]})
        self.assertEqual({r["name"] for r in answer["table"]["requirements"]}, {"REQ-1", "REQ-2"})
        for same in ("Decision", "decision", "core:Decision", "meeting:Decision", "object:决定", "object:Decision"):
            self.assertEqual(self.ask(same), answer, same)
        code, text = self.run_cli("impact", "决定")
        self.assertEqual(code, 0)
        self.assertIn("业务对象 决定（Decision）\n存在表 decisions「决定」\n直接读写它的代码：2 处\n", text)
        self.assertRegex(text, r"app/store.py:\d+  decide（写）  \[REQ-2\]")

    def test_both_ways_to_say_where_it_is_stored(self):
        self.assertEqual(self.ask("议程")["table"]["name"], "agendas")  # source: example_db.agendas
        self.assertEqual(self.ask("待办")["type"], "core:Task")  # by an alias

    def test_an_object_whose_table_no_code_uses(self):
        code, text = self.run_cli("impact", "议题")
        self.assertEqual(code, 0)
        self.assertIn("代码里没有查到读写 example_db.topics 的地方", text)
        self.assertIn("不等于没有影响", text)
        self.assertIsNone(self.ask("Meeting")["table"])
        code, text = self.run_cli("chain", "议题")
        self.assertEqual(code, 2)
        self.assertIn("业务对象 议题（Topic） 没有对上表", text)

    def test_other_answers_say_what_a_table_means(self):
        self.assertEqual([o["label"] for o in self.ask("table:decisions")["objects"]], ["决定"])
        self.assertIn("tasks「任务」", self.run_cli("impact", "REQ-2")[1])
        self.assertIn("表 decisions「决定」", self.run_cli("chain", "决定")[1])
        self.assertIn("decisions「决定」（写）", self.run_cli("chain", "POST /decisions/1/confirm")[1])
        self.assertIn("业务对象 6 个，4 个对上了代码用到的表。没对上的：\n  议题（Topic）", self.run_cli("chain")[1])

    def test_a_class_of_that_name_comes_first(self):
        self.repo.commit("a class", {"app/kinds.py": "class Decision:\n    pass\n"})
        answer = self.ask("Decision")
        self.assertEqual((answer["kind"], answer["also"]), ("definition", ["object:core:Decision"]))
        self.assertIn("同名的业务对象用 object:core:Decision 查", self.run_cli("impact", "Decision")[1])
        self.assertEqual(self.ask("object:core:Decision")["kind"], "object")
        self.assertEqual(self.ask("决定")["kind"], "object")

    def test_the_pages(self):
        out, beside = self.root / "map.html", self.root / "chain.html"
        text = self.run_cli("trace", "--out", str(out), "--chain", str(beside))[1]
        self.assertIn("业务对象 6 个，4 个对上了代码用到的表", text)
        for page in (out, beside):
            data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                        page.read_text(encoding="utf-8"), re.S)[1])
            self.assertEqual({o["label"]: o["table"] for o in data["ontology"]["objects"] if o["table"]},
                             {"议程": "agendas", "决定": "decisions", "人员": "people", "任务": "tasks"})
            related = {o["type"]: o.get("related") for o in data["ontology"]["objects"]}
            self.assertEqual(related["Agenda"], ["Topic", "core:Meeting"])
            self.assertEqual(related["core:Decision"], [])
        page = out.read_text(encoding="utf-8")
        self.assertIn('[[true, "三维"], [false, "平面"]]', page)
        self.assertNotRegex(page, r"<script[^>]+src=|<link")  # works offline

    def test_edits_count_at_once_and_a_release_leaves_them_out(self):
        self.ask("决定")  # the trace is kept from here on
        parts = json.loads(json.dumps(ONTOLOGY["mappings.json"]))
        parts["mappings"]["core:Decision"]["label"] = "决议"
        (self.root / "ontology/mappings.json").write_text(json.dumps(parts), encoding="utf-8")
        self.assertEqual(self.ask("决议")["kind"], "object")
        self.assertEqual(self.ask("决定")["kind"], "unclear")
        out = self.root / "facts.jsonl"
        self.assertEqual(self.run_cli("export", "--system", "m", "--release", "1", "--commit", "HEAD",
                                      "--out", str(out))[0], 0)
        self.assertNotIn("决", out.read_text(encoding="utf-8"))

    def export(self, *more: str) -> tuple[Release, str]:
        out = self.root / "facts.jsonl"
        code, text = self.run_cli("export", "--system", "m", "--release", "1", "--commit", "HEAD",
                                  "--out", str(out), *more)
        self.assertEqual(code, 0, text)
        return Release([json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]), text

    def test_a_release_can_be_asked_by_business_name(self):
        release, text = self.export("--ontology")
        self.assertIn("业务对象 6 个，4 个对上了代码用到的表", text)
        answer = release.impact("决定")
        self.assertEqual((answer["kind"], answer["thing"]["id"], answer["table"]["id"]),
                         ("object", "object:core:Decision", "table:decisions"))
        self.assertEqual(answer["thing"]["basis"], "unconfirmed")
        # The same as from the command line, and as asking for the table.
        told = self.ask("决定")
        table = release.impact("table:decisions")
        self.assertEqual({e["id"] for e in answer["entries"]["items"]},
                         {f"endpoint:{r['method']} {r['url']}" for r in told["table"]["routes"]})
        self.assertEqual({r["name"] for r in answer["requirements"]["items"]},
                         {r["name"] for r in told["table"]["requirements"]})
        self.assertEqual({c["id"].rpartition("::")[2] for c in answer["code"]["items"]},
                         {c["name"] for c in told["code"]})
        for part in ("entries", "code", "requirements"):
            self.assertEqual(answer[part], table[part])
        for same in ("Decision", "decision", "core:Decision", "meeting:Decision", "object:决定", "object:Decision"):
            self.assertEqual(release.impact(same)["thing"]["id"], "object:core:Decision", same)
        self.assertEqual(release.impact("待办")["table"]["id"], "table:tasks")
        self.assertEqual(release.chain("决定")["entries"], answer["entries"])
        self.assertEqual(release.evidence("决定")["to"]["stored_in"]["items"][0]["id"], "table:decisions")
        self.assertEqual([t["id"] for t in release.find("待办", "object")["found"]["items"]], ["object:core:Task"])

    def test_other_answers_of_a_release_say_what_a_table_means(self):
        release, _ = self.export("--ontology")
        named = [{"id": "object:core:Decision", "name": "Decision", "label": "决定"}]
        self.assertEqual(release.impact("table:decisions")["objects"], named)
        self.assertEqual(release.chain("table:decisions")["objects"], named)
        for what in ("POST /decisions/1/confirm", "app/store.py:decide"):
            tables = {t["id"]: t["objects"] for t in release.chain(what)["tables"]["items"]}
            self.assertEqual(tables["table:decisions"], named)

    def test_an_object_of_a_release_whose_table_no_code_uses(self):
        release, _ = self.export("--ontology")
        for ask in (release.impact, release.chain):
            answer = ask("议题")
            self.assertEqual((answer["kind"], answer["table"], answer["entries"]["total"]), ("object", None, 0))
            self.assertIn("example_db.topics", answer["unknown"]["items"][0]["detail"])
            self.assertIn("不等于没有影响", answer["note"])
        self.assertEqual(release.not_told["object"], 2)

    def test_a_class_or_capability_of_that_name_in_a_release(self):
        self.repo.commit("same names", {
            "app/kinds.py": "class Decision:\n    pass\n",
            "reqkb.json": json.dumps({"capabilities": [{"id": "d", "name": "决定", "about": "x"}], "requirements": {
                "REQ-1": {"capability": "d", "goal": "g", "source": "app/web.py"}}})})
        release, _ = self.export("--ontology")
        for what, other in (("Decision", "implementation:app/kinds.py::Decision"), ("决定", "capability:d")):
            self.assertEqual({c["id"] for c in release.impact(what)["candidates"]["items"]},
                             {"object:core:Decision", other})

    def test_a_release_tells_names_only_if_asked_and_only_those_released(self):
        release, text = self.export()
        self.assertIn("没有写进发布包", text)
        self.assertEqual(release.impact("决定")["kind"], "none")
        self.assertNotIn("objects", release.impact("table:decisions"))
        parts = json.dumps(ONTOLOGY["mappings.json"], ensure_ascii=False).replace("决定", "决议")
        (self.root / "ontology/mappings.json").write_text(parts, encoding="utf-8")
        release, _ = self.export("--ontology")
        self.assertEqual((release.impact("决定")["kind"], release.impact("决议")["kind"]), ("object", "none"))
        release, _ = self.export("--ontology", str(self.root / "ontology"))
        self.assertEqual(release.impact("决议")["kind"], "object")

    def test_broken_files_are_named(self):
        (self.root / "ontology/mappings.json").write_text("{", encoding="utf-8")
        code, text = self.run_cli("impact", "决定")
        self.assertNotEqual(code, 0)
        self.assertIn("ontology/mappings.json", text)


class Private(Case):
    parts = None

    def test_a_directory_kept_elsewhere(self):
        self.assertEqual(self.run_cli("impact", "决定")[0], 2)
        self.assertNotIn("objects", self.ask("table:decisions"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("不是 ontology-core 格式", self.run_cli("impact", "决定", "--ontology", tmp)[1])
            for name, content in ONTOLOGY.items():
                Path(tmp, name).write_text(json.dumps(content), encoding="utf-8")
            self.assertEqual(self.ask("决定", "--ontology", tmp)["kind"], "object")
            self.assertEqual(self.run_cli("chain", "决定", "--ontology", tmp)[0], 0)
        code, text = self.run_cli("export", "--system", "m", "--release", "1", "--commit", "HEAD",
                                  "--out", str(self.root / "f.jsonl"), "--ontology")
        self.assertEqual(code, 1)
        self.assertIn("这个提交里没有业务对象目录", text)
        self.assertIn("没有业务对象目录", self.run_cli("impact", "决定", "--ontology", tmp)[1])

    def test_another_directory_of_that_name(self):
        self.repo.commit("code", {"ontology/__init__.py": "", "ontology/manifest.json": "[]"})
        self.assertNotIn("objects", self.ask("table:decisions"))


class Tables(unittest.TestCase):
    def stored(self, tables: str, **mapping) -> dict:
        found = ontology.link({"namespace": "x", "entities": {}, "aliases": {}, "problems": [],
                               "mappings": {"Order": mapping}}, dict.fromkeys(tables.split()))
        return found["objects"][0]

    def test_which_table_is_meant(self):
        for tables, mapping, table in (
                ("orders", {"table": "Orders"}, "orders"),
                ("orders", {"source": "shop.public.orders"}, "orders"),
                ("public.orders", {"table": "orders"}, "public.orders"),
                ("orders old.orders", {"table": "orders"}, "orders"),
                ("crm.orders", {"source": "shop.orders"}, None),
                ("shop_order", {"table": "orders"}, None),  # never by likeness
                ("shop_order orders", {"table": "orders", "source": "db.shop_order"}, "shop_order"),
                ("orders", {"table": "orders", "source": "https://example.com/api/orders"}, "orders"),
                ("orders", {}, None), ("orders", {"table": 3}, None)):
            self.assertEqual(self.stored(tables, **mapping)["table"], table, (tables, mapping))
        self.assertIn("a.orders、b.orders", self.stored("a.orders b.orders", table="orders")["problem"])


if __name__ == "__main__":
    unittest.main()
