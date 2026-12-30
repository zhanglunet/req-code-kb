"""A call chain as a diagram, and the check of a description in plain words."""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import chain, explain, flow
from reqkb.cli import main

APP = '''from flask import Flask
app = Flask(__name__)


@app.post("/posts/<int:id>")
def update(id):
    post = get_post(id)
    if not post.title:
        return "no title"
    helper()
    db.execute("UPDATE post SET title = ? WHERE id = ?", (1, id))
    audit(id)
    later(id)
    return "ok"


def get_post(id):
    return db.execute("SELECT * FROM post WHERE id = ?", (id,)).fetchone()


def helper():
    return 1


def audit(id, notify=False):
    if notify:
        log()


def log():
    db.execute("INSERT INTO log VALUES (1)")


def later(id):
    store = pick()
    store.archive(id)


class Store:
    def archive(self, id):
        db.execute("DELETE FROM old")


@app.get("/posts/<int:id>")
def show(id):
    return get_post(id)
'''

GOOD = """# 修改文章

- 起点：`POST /posts/<int:id>`
- 提交：`{commit}`

## 一句话说明

作者改一篇文章的标题。`app.py:5-14`

## 步骤

1. 按编号找到文章。`app.py:18`
2. 没有标题就不改。`app.py:8-9`
3. 保存新的标题。
   `app.py:11`

## 用到的数据

| 表 | 说明 |
| --- | --- |
| `post` | 文章，改标题。`app.py:11` |

## 没有查清的

- 归档的地方看不出去向。
"""


def edges(drawing):
    """{(from, to): (solid, text)} with the first line of each box."""
    names = {m[1]: m[2].split("<br/>")[0] for m in re.finditer(r'^  (\w+)\W+"(.*?)"\W*$', drawing, re.M)}
    return {(names[m[1]], names[m[4]]): (m[2] == "-->", m[3] or "")
            for m in re.finditer(r'^  (\w+) (-->|-\.->)(?:\|"(.*?)"\|)? (\w+)$', drawing, re.M)}


class Diagram(unittest.TestCase):
    def setUp(self):
        self.data = chain.chains_of({"app.py": APP}) | {"commit": "c" * 40}
        self.route = chain.look_up(self.data, "POST /posts/3")["routes"][0]

    def test_holds_what_the_chain_holds(self):
        found = edges(flow.flowchart(flow.graph(self.data, self.route)))
        start = "接口 POST /posts/＜int:id＞"
        self.assertEqual(found, {
            (start, "update"): (True, ""),
            ("update", "get_post"): (True, ""),
            ("update", "audit"): (True, ""),
            ("update", "later"): (True, ""),
            ("update", "post"): (True, "写"),
            ("get_post", "post"): (True, "读"),
            ("audit", "log"): (False, ""),  # by the arguments given
            ("log", "log"): (False, "写"),
            ("later", "查不到去向"): (False, ""),
        })

    def test_every_table_and_unknown_call_is_there(self):
        for route in self.data["routes"]:
            drawn = flow.graph(self.data, route)
            tables = {node.lines[-1] for node in drawn.nodes.values() if node.kind == flow.TABLE}
            self.assertEqual(tables, set(chain.tables_of(self.data, route)))
        unknown = [n for n in flow.graph(self.data, self.route).nodes.values() if n.kind == flow.UNKNOWN]
        self.assertIn("store.archive", unknown[0].lines[1])

    def test_each_use_of_a_table_keeps_its_own_certainty(self):
        app = APP.replace("    if notify:\n        log()\n", '    db.execute("SELECT 1 FROM log")\n    if notify:\n'
                                                                '        db.execute("INSERT INTO log VALUES (1)")\n')
        data = chain.chains_of({"app.py": app})
        route = chain.look_up(data, "POST /posts/3")["routes"][0]
        self.assertEqual(edges(flow.flowchart(flow.graph(data, route)))["audit", "log"], (True, "读、可能写"))

    def test_what_is_left_out_is_told(self):
        self.assertIn("1 个不碰数据表的函数，没有画出：helper", flow.graph(self.data, self.route).notes[0])
        drawn = flow.graph(self.data, self.route, most=2)
        self.assertEqual(sum(n.kind == flow.STEP for n in drawn.nodes.values()), 2)
        self.assertRegex(drawn.nodes["more"].lines[0], r"还有 \d 个函数没有画出")
        self.assertIn("log", drawn.nodes["more"].lines[1])

    def test_sequence_follows_the_source(self):
        text, _ = flow.sequence(self.data, self.route)
        order = [text.index(part) for part in ("get_post（第 7 行）", "读 post（第 18 行）", "写 post（第 11 行）",
                                               "audit（第 12 行）", "log（第 27 行）（不一定走到）", "第 36 行，查不到去向")]
        self.assertEqual(order, sorted(order))
        cut, notes = flow.sequence(self.data, self.route, most=1)
        self.assertIn("没有画出", cut)
        self.assertIn("只画了 1 个", notes[-1])

    def test_sequence_shows_what_is_done_again(self):
        app = APP.replace("    helper()\n", "    log()\n").replace("    later(id)\n    return", "    log()\n    return") \
            .replace("    if notify:\n", '    db.execute("SELECT 1 FROM old")\n    get_post(id)\n'
                                          '    db.execute("SELECT 2 FROM old")\n    if notify:\n')
        data = chain.chains_of({"app.py": app})
        text, _ = flow.sequence(data, chain.look_up(data, "POST /posts/3")["routes"][0])
        order = [text.index(part) for part in ("log（第 10 行）\n", "读 old（第 26 行）\n", "get_post（第 27 行）\n",
                                               "读 old（第 28 行）\n", "log（第 13 行）\n")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(text.count("写 log"), 1)  # not opened again

    def test_sequence_keeps_to_the_arguments_of_each_call(self):
        app = APP.replace("    helper()\n", "    audit(id, False)\n").replace("audit(id)\n", "audit(id, True)\n") \
            .replace("    later(id)\n    return", "    audit(id, False)\n    return")
        data = chain.chains_of({"app.py": app})
        text, _ = flow.sequence(data, chain.look_up(data, "POST /posts/3")["routes"][0])
        first, second, third = (text.index(f"audit（第 {line} 行）") for line in (10, 12, 13))
        self.assertIn("写 log（第 31 行）（不一定走到）", text[first:second])
        self.assertIn("写 log（第 31 行）\n", text[second:third])
        self.assertNotIn("log", text[third:])

    def test_middleware_is_one_box(self):
        data = {"routes": [], "tables": {"log": {}, "post": {}}, "steps": [
            {"name": name, "path": "a.ts", "line": line, "end": line + 1, "code": "", "calls": [], "sql": [],
             "unknown": [], "tables": [{"line": line, "how": how, "table": table, "by": "sql"}]}
            for name, line, how, table in (("handle", 1, "read", "post"), ("track", 5, "write", "log"))]}
        route = {"method": "GET", "url": "/", "kind": "http", "trigger": "", "path": "a.ts", "line": 1,
                 "framework": "", "handler": 0, "unknown": [],
                 "around": [{"to": 1, "line": 9, "path": "a.ts", "way": "middleware"}]}
        drawn = flow.graph(data, route)
        self.assertEqual(drawn.nodes["ahead"].lines, ["每次都先经过的中间件", "track", "写：log"])
        self.assertNotIn("s1", drawn.nodes)
        self.assertIn("s1", flow.graph(data, route, middleware=True).nodes)

    def test_text_of_others_cannot_break_out(self):
        text = flow.escape('a"] --> b; click x <script> #1 `style:x#gt;')
        self.assertEqual(text, "a＂] --＞ b； click x ＜script＞ ＃1 ｀style:x＃gt；")

    def test_no_codes_in_place_of_signs(self):
        # Not every reader of Mermaid turns "#60;" back into "<".
        for drawing in (flow.flowchart(flow.graph(self.data, self.route)), flow.sequence(self.data, self.route)[0]):
            self.assertIn("/posts/＜int:id＞", drawing)
            self.assertNotRegex(drawing, r"#\w+;|&\w+;")


class Reading(unittest.TestCase):
    def test_statements(self):
        told = explain.read(GOOD.format(commit="abc1234"))
        self.assertEqual((told.start, told.commit), ("POST /posts/<int:id>", "abc1234"))
        self.assertEqual([(s.section, s.text, [str(x) for x in s.sources]) for s in told.statements], [
            ("一句话说明", "作者改一篇文章的标题。", ["app.py:5-14"]),
            ("步骤", "按编号找到文章。", ["app.py:18"]),
            ("步骤", "没有标题就不改。", ["app.py:8-9"]),
            ("步骤", "保存新的标题。", ["app.py:11"]),
            ("用到的数据", "post | 文章，改标题。", ["app.py:11"]),
            ("没有查清的", "归档的地方看不出去向。", [])])

    def test_paths_and_other_code(self):
        one = explain.read("## 规则\n\n- 看 `http://localhost:80` 和 `12:30`（`app/[id]/(x)/route.ts:3`、`./a.py:4`）。\n").statements[0]
        self.assertEqual([str(s) for s in one.sources], ["app/[id]/(x)/route.ts:3", "a.py:4"])
        self.assertEqual(one.names, ["http://localhost:80", "12:30"])

    def test_drawings_and_comments_say_nothing(self):
        self.assertEqual(explain.read("# 题\n\n## 流程图\n\n由 reqkb 画出。\n\n```mermaid\na --> b\n```\n\n- 注\n\n"
                                      "<!-- 无\n\n关 -->\n").statements, [])


class Command(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "repo").mkdir()
        self.repo = Repo(self.root / "repo")
        self.commit = self.repo.commit("first", {"app.py": APP})
        self.file = self.root / "told.md"

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([args[0], *args[1:], "--repo", str(self.repo.path)])
        return code, out.getvalue(), err.getvalue()

    def check(self, *changes):
        text = GOOD.format(commit=self.commit)
        for old, new in changes:
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.file.write_text(text, encoding="utf-8")
        code, out, _ = self.run_cli("explain", "--check", str(self.file), "--json")
        found = json.loads(out)["files"][0]
        self.assertEqual(code, 0 if found["good"] else 1)
        return found["problems"] + [p for s in found["statements"] for p in s["problems"]], found["reminders"]

    def test_a_good_one(self):
        self.assertEqual(self.check(), ([], []))
        out = self.run_cli("explain", "--check", str(self.file))[1]
        self.assertIn("5 条说明，出处都在，也没有过期", out)
        self.assertIn("话说得对不对，还要由人", out)

    def test_what_does_not_hold(self):
        for change, expected in {
            ("按编号找到文章。`app.py:18`", "按编号找到文章。"): "没有写出处",
            ("`app.py:18`", "`other.py:18`"): "没有这个文件",
            ("`app.py:18`", "`app.py:180`"): "行号不对",
            ("`app.py:18`", "`app.py:18-17`"): "行号不对",
            ("`app.py:18`", "`app.py:15-16`"): "这里是空行",
            ("按编号", "按 `slug` "): "`slug` 没有出现在写明的出处里",
            ("起点：`POST", "起点：`PUT"): "没有这个起点了",
            (self.commit, "0" * 40): "没有提交",
            (f"- 提交：`{self.commit}`\n", ""): "没有写明提交",
        }.items():
            with self.subTest(expected=expected, change=change[1]):
                problems, _ = self.check(change)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(expected, problems[0])

    def test_an_empty_one_is_not_good(self):
        self.file.write_text("# 题\n", encoding="utf-8")
        self.assertEqual(self.run_cli("explain", "--check", str(self.file))[0], 1)

    def test_lines_that_moved_or_changed(self):
        self.repo.commit("move", {"app.py": "import os\n" + APP})
        self.assertEqual(self.check(), ([], []))
        self.repo.commit("change", {"app.py": "import os\n" + APP.replace("SELECT *", "SELECT id")})
        problems, _ = self.check()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("过期了", problems[0])
        self.repo.git("mv", "app.py", "web.py")
        self.repo.commit("rename", {})
        self.assertIn("没有这个文件了", self.check()[0][0])

    def test_reminders(self):
        _, reminders = self.check(("保存新的标题。\n   `app.py:11`", "会归档。`app.py:41`"), ("改标题。`app.py:11`", "找到它。`app.py:18`"),
                                  ("- 归档的地方看不出去向。\n", ""), ("`app.py:5-14`", "`app.py:5-9`"))
        text = "\n".join(reminders)
        self.assertIn("app.py:41 不在这个起点的调用链上", text)
        self.assertIn("没有说到它会写表 post（app.py:11）", text)
        self.assertIn("1 处没有查清", text)

    def test_the_diagram_in_its_words(self):
        self.check()
        code, _, err = self.run_cli("flow", "--words", str(self.file), "--out", str(self.file))
        self.assertEqual((code, err), (0, ""))
        text = self.file.read_text(encoding="utf-8")
        found = edges(text)
        one, two, three = "① 按编号找到文章。", "② 没有标题就不改。", "③ 保存新的标题。"
        self.assertEqual([found[one, two], found[two, three], found[one, "文章"], found[three, "文章"]],
                         [(True, ""), (True, ""), (True, "读"), (True, "写")])
        self.assertIn((three, "查不到去向"), found)
        self.assertLess(text.index("## 流程图"), text.index("## 一句话说明"))
        # The result is a description itself, and drawn again it stays the same.
        self.assertEqual(self.run_cli("explain", "--check", str(self.file))[0], 0)
        self.run_cli("flow", "--words", str(self.file), "--out", str(self.file))
        self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_a_step_that_does_not_hold_is_shown_as_unknown(self):
        self.check(("`app.py:8-9`", "`app.py:800`"))
        code, out, err = self.run_cli("flow", "--words", str(self.file))
        self.assertEqual(code, 0)
        self.assertIn("第 2 步的出处对不上", out)
        self.assertNotIn("没有标题就不改", out)
        self.assertIn("--check", err)

    def test_a_step_that_the_arguments_rule_out_is_not_certain(self):
        self.repo.commit("audit", {"app.py": APP.replace("        log()\n", '        db.execute("INSERT INTO log VALUES (1)")\n')})
        self.commit = self.repo.git("rev-parse", "HEAD")
        self.check(("没有标题就不改。`app.py:8-9`", "有时记日志。`app.py:26-27`"))
        found = edges(self.run_cli("flow", "--words", str(self.file))[1])
        self.assertEqual(found["① 按编号找到文章。", "② 有时记日志。"], (False, ""))
        self.assertEqual(found["② 有时记日志。", "log"], (False, "写"))
        self.assertEqual(found["② 有时记日志。", "③ 保存新的标题。"], (True, ""))

    def test_no_diagram_from_a_commit_that_is_not_there(self):
        self.check((self.commit, "0" * 40))
        code, out, err = self.run_cli("flow", "--words", str(self.file))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("没有提交", err)

    def test_the_material(self):
        code, out, _ = self.run_cli("explain", "POST /posts/3")
        self.assertEqual(code, 0)
        for part in (f"- 提交：`{self.commit}`", "- 起点：`POST /posts/<int:id>`", "18      return db.execute(",
                     "? 第 36 行查不到去向", "### log\n\n`app.py:30-31`，不一定走到"):
            self.assertIn(part, out)
        small = self.run_cli("explain", "POST /posts/3", "--budget", "40")[1]
        self.assertIn("## 没有放进来的代码", small)
        # The empty form is no description yet.
        form = re.search(r"````markdown\n(.*?)````", out, re.S)[1]
        self.file.write_text(form, encoding="utf-8")
        self.assertEqual(self.run_cli("explain", "--check", str(self.file))[0], 1)

    def test_which_starting_point(self):
        code, out, err = self.run_cli("flow", "/posts/3")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("GET /posts/<int:id>  app.py:44", err)
        self.assertEqual(self.run_cli("flow", "app.py:44")[0], 0)
        self.assertEqual(self.run_cli("flow", "GET /posts/＜int:id＞")[0], 0)
        self.assertEqual(self.run_cli("flow", "POST /none")[0], 2)
        self.assertEqual(self.run_cli("flow")[0], 1)
        self.assertEqual(self.run_cli("explain")[0], 1)

    def test_two_with_the_same_address(self):
        one = "from flask import Flask\napp = Flask(__name__)\n\n\n@app.get('/health')\ndef health():\n" \
              "    return db.execute('SELECT * FROM %s')\n"
        self.commit = self.repo.commit("two", {"a/app.py": one % "one", "b/app.py": one % "two"})
        code, out, _ = self.run_cli("explain", "b/app.py:5")
        self.assertEqual(code, 0)
        self.assertIn("- 起点：`GET /health（b/app.py:5）`", out)
        text = f"- 起点：`GET /health（b/app.py:5）`\n- 提交：`{self.commit}`\n\n## 步骤\n\n1. 看状态。`b/app.py:7`\n"
        self.file.write_text(text, encoding="utf-8")
        self.repo.commit("moved", {"b/app.py": "# a line more\n" + one % "two"})
        code, out, _ = self.run_cli("explain", "--check", str(self.file))
        self.assertEqual(code, 0)
        self.assertNotIn("不在这个起点的调用链上", out)
        code, out, _ = self.run_cli("flow", "--words", str(self.file))
        self.assertEqual(code, 0)
        self.assertIn("two", out)
        self.file.write_text(text.replace("（b/app.py:5）", ""), encoding="utf-8")
        code, out, _ = self.run_cli("explain", "--check", str(self.file))
        self.assertEqual(code, 1)
        self.assertIn("`GET /health（b/app.py:6）`", out)

    def test_files(self):
        target = self.root / "flow.md"
        self.run_cli("flow", "POST /posts/3", "--sequence", "--out", str(target))
        self.assertIn("```mermaid\nsequenceDiagram\n", target.read_text(encoding="utf-8"))
        target = self.root / "flow.mmd"
        self.run_cli("flow", "POST /posts/3", "--out", str(target))
        self.assertTrue(target.read_text(encoding="utf-8").startswith("flowchart TD\n"))


class Examples(unittest.TestCase):
    """Those in the docs were made with these commands."""

    def test_each_statement_has_a_source(self):
        files = sorted((ROOT / "examples" / "flow").glob("*.md"))
        self.assertEqual(len(files), 3)
        for path in files:
            with self.subTest(file=path.name):
                told = explain.read(path.read_text(encoding="utf-8"))
                self.assertRegex(told.commit, r"^[0-9a-f]{40}$")
                self.assertTrue(all(s.sources for s in told.statements if s.section != "没有查清的"))

    def test_the_guide_shows_one_of_them(self):
        drawings = re.findall(r"```mermaid\n.*?```", (ROOT / "docs" / "flow.md").read_text(encoding="utf-8"), re.S)
        made = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "examples" / "flow").glob("*.md"))
        self.assertTrue(drawings)
        for drawing in drawings:
            self.assertIn(drawing, made)


if __name__ == "__main__":
    unittest.main()
