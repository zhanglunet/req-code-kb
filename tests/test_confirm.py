"""The page on which people of the business confirm a draft, and their answers written back."""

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

from test_draft import APP, FIRST, SECOND
from test_trace import Repo

from reqkb import confirm
from reqkb.cli import main

FILES = {"app.py": APP + '''

@app.post("/branches")
def keep():
    db.execute("INSERT INTO audit_logs (id) VALUES (1)")
    return db.execute("SELECT id FROM branches").fetchall()
''', "db/001.sql": FIRST, "db/002.sql": SECOND + "CREATE TABLE branches (id INTEGER PRIMARY KEY);",
         "db/003.sql": "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY);"}


class Confirm(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "library"
        root.mkdir()
        Repo(root).commit("REQ-1 first", FILES)
        self.out = Path(tmp.name) / "draft"
        self.answers = Path(tmp.name) / "answers.txt"
        code, self.said = self.run_cli("ontology", "--repo", str(root), "--out", str(self.out))
        self.assertEqual(code, 0, self.said)

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main([*args])
        return code, out.getvalue()

    def read(self, name: str):
        text = (self.out / name).read_text(encoding="utf-8")
        return json.loads(text) if name.endswith(".json") else text

    def write(self, name: str, content) -> None:
        (self.out / name).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")

    def answer(self, answers: dict, **more) -> tuple[int, str]:
        given = {"format": confirm.FORMAT, "id": self.read("confirm.json")["id"], "by": "流通部", "on": "2027-01-02",
                 "answers": answers} | more
        self.answers.write_text(f"你好，{{见下面}}\n----- 答案开始 -----\n{json.dumps(given, ensure_ascii=False)}\n---- 完",
                                encoding="utf-8")
        return self.run_cli("confirm", str(self.out), "--answers", str(self.answers))

    def data(self) -> dict:
        page = self.read(confirm.PAGE_FILE)
        return json.loads(re.search(r"^const D = (.*);$", page, re.M)[1])

    def test_what_is_asked(self):
        asked = {one["type"]: one for one in self.read("confirm.json")["objects"]}
        self.assertEqual({t: one["ask"] for t, one in asked.items()},
                         {"Loan": True, "Book": True, "Reader": True, "Branch": True, "AuditLog": False})
        self.assertEqual(asked["Loan"]["states"], [{"field": "status", "say": "", "values": {"out": "", "back": "", "lost": ""}}])
        # What the code declares needs no answer.
        self.assertEqual([(link["name"], link["to"], link["why"]) for link in asked["Loan"]["links"]],
                         [("book", "Book", "joined"), ("branch", "Branch", "guess")])
        self.assertIn("4 个还只有英文名", self.said)

    def test_the_page_stands_alone(self):
        asked = self.read("confirm.json")
        loan = next(one for one in asked["objects"] if one["type"] == "Loan")
        loan["name"], loan["about"] = "借阅", "</script><b>x"
        self.write("confirm.json", asked)
        code, said = self.run_cli("confirm", str(self.out))
        self.assertEqual(code, 0, said)
        self.assertIn("3 个还只有英文名", said)
        page = self.read(confirm.PAGE_FILE)
        self.assertEqual(page.count("</script>"), 1)
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, r"https?://|innerHTML")
        shown = {one["type"]: one for one in self.data()["objects"]}
        self.assertEqual((shown["Loan"]["name"], shown["Loan"]["about"]), ("借阅", "</script><b>x"))
        self.assertNotIn("AuditLog", shown)
        # A suggestion is not an answer.
        self.assertNotIn("label", self.read("mappings.json")["mappings"]["Loan"])

    def test_answers_are_written_back(self):
        code, said = self.answer({
            "Loan": {"use": "yes", "name": " 借阅\n", "also": "借书单、借条，借阅", "states": {"status": {"out": "借出中", "back": "已还", "lost": None}},
                     "links": {"book": "yes", "branch": "yes"}, "note": "续借不算新的"},
            "Book": {"use": "yes", "name": "图书"}, "Branch": {"use": None}, "Reader": {"use": "no"}},
            probes=[{"question": "上周借出几本？", "expect": "28 本", "where": "周报"}, {"question": ""}], missing="预约")
        self.assertEqual(code, 0, said)
        model, mappings = self.read("model.json")["entities"], self.read("mappings.json")["mappings"]
        self.assertNotIn("Reader", model | mappings)
        loan = model["Loan"]
        self.assertEqual(loan["relations"], {"book": "Book", "branch": "Branch"})  # and none to the reader
        self.assertEqual(loan["attributes"]["status"]["meanings"], {"out": "借出中", "back": "已还"})
        self.assertNotIn("branch_id", loan["attributes"])
        self.assertEqual(loan["notes"], "业务人员补充：续借不算新的")
        self.assertEqual(mappings["Loan"], {"table": "loans", "label": "借阅", "fields": {"book": "book_id", "branch": "branch_id"}})
        self.assertEqual(self.read("aliases.json")["aliases"], {"借书单": "Loan", "借条": "Loan"})
        self.assertEqual(self.read("probes.json")["probes"], [{"question": "上周借出几本？", "expect": "28 本（在这里核对：周报）"}])
        review = self.read("review.md").partition("## 业务人员的回答（流通部，2027-01-02）")[2]
        done, _, left = review.partition("仍然待确认的")
        self.assertIn("Reader：用不到，已删掉，指向它的关系 Loan.reader 也删了", done)
        for text in ("lost 是什么意思", "Branch：是不是业务上会用到的", "没有的：预约"):
            self.assertIn(text, left)
        self.assertFalse([*self.out.glob("*.new")])
        # The same once more adds nothing, and what was removed is no longer asked.
        before = [self.read(n) for n in (confirm.MODEL, confirm.MAPPINGS, confirm.ALIASES, confirm.PROBES)]
        code, said = self.run_cli("confirm", str(self.out), "--answers", str(self.answers))
        self.assertIn("Reader 已经不在初稿里", said)
        self.assertEqual([self.read(n) for n in (confirm.MODEL, confirm.MAPPINGS, confirm.ALIASES, confirm.PROBES)], before)

    def test_no_to_a_relation(self):
        self.answer({"Loan": {"use": "yes", "links": {"book": "no", "branch": "no"}}})
        loan = self.read("model.json")["entities"]["Loan"]
        self.assertEqual(loan["relations"], {"reader": "Reader"})
        self.assertEqual(loan["attributes"]["book_id"], {"type": "integer", "unit": "none"})
        self.assertIn("branch_id", loan["attributes"])
        self.assertNotIn("notes", loan)
        self.assertEqual(self.read("mappings.json")["mappings"]["Loan"]["fields"], {"reader": "reader_id"})

    def test_no_question_is_left_about_what_was_removed(self):
        _, said = self.answer({"Loan": {"use": "yes", "name": "借阅"}, "Branch": {"use": "no"}, "Book": {"use": "no"}})
        self.assertNotIn("是不是指向", said)
        self.assertEqual(self.read("model.json")["entities"]["Loan"]["relations"], {"reader": "Reader"})

    def test_what_does_not_fit_is_told(self):
        _, said = self.answer({"Loan": {"use": "yes", "name": "单子"}, "Book": {"use": "yes", "name": "单子", "also": "单子"},
                               "Nothing": {"use": "no"}, "Reader": {"use": "yes", "states": {"x": {"y": "z"}}, "links": ["book"]}})
        self.assertIn("Book 和 Loan 都叫“单子”", said)
        self.assertIn("“单子”既指 Book，又指 Loan", said)
        self.assertIn("Nothing 已经不在初稿里", said)
        self.assertNotIn("label", self.read("mappings.json")["mappings"]["Book"])
        self.assertEqual(self.read("aliases.json")["aliases"], {})

    def test_a_name_that_is_another_name_of_something_else(self):
        _, said = self.answer({"Loan": {"use": "yes", "name": "借阅", "also": "单子"}, "Book": {"use": "yes", "name": "单子"}})
        self.assertIn("Book 和 Loan 都叫“单子”", said)
        self.assertNotIn("label", self.read("mappings.json")["mappings"]["Book"])

    def test_a_question_answered_later(self):
        asked = {"question": "几本？", "where": "周报"}
        for expect, wanted in (("", "待确认（在这里核对：周报）"), ("28", "28（在这里核对：周报）"), ("28", "28（在这里核对：周报）"), ("30", None)):
            _, said = self.answer({}, probes=[asked | {"expect": expect}])
            self.assertEqual("没有改" in said, wanted is None, said)
            self.assertEqual(self.read("probes.json")["probes"], [{"question": "几本？", "expect": wanted or "28（在这里核对：周报）"}])

    def test_nothing_changes_when_it_cannot_be_read(self):
        before = {path.name: path.read_bytes() for path in self.out.iterdir()}
        self.assertIn("不是给这份初稿的", self.answer({}, id="other")[1])
        self.answers.write_text("只复制了前一半 {", encoding="utf-8")
        code, said = self.run_cli("confirm", str(self.out), "--answers", str(self.answers))
        self.assertNotEqual(code, 0)
        self.assertIn("没有在里面找到", said)
        self.assertEqual({path.name: path.read_bytes() for path in self.out.iterdir()}, before)
        self.write("confirm.json", {"format": confirm.FORMAT, "objects": [{}]})
        self.assertIn("格式不对", self.run_cli("confirm", str(self.out))[1])


if __name__ == "__main__":
    unittest.main()
