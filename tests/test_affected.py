"""Requirements on the call chains: endpoints and tables of each, and back."""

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

from reqkb.cli import main

MODELS = """from flask_sqlalchemy import SQLAlchemy
db = SQLAlchemy()


class Post(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    def label(self):
        return "post"


class Log(db.Model):
    id = db.Column(db.Integer, primary_key=True)
"""
STORE = """from app.models import Log, Post, db


def load():
    note()
    return Post.query.all()


def note():
    db.session.add(Log())
"""
VIEWS = """from flask import Flask
from app.store import load, note
app = Flask(__name__)


@app.get("/posts")
def posts():
    return load()


@app.get("/ping")
def ping():
    return note()
"""


class Affected(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.repo = repo = Repo(cls.root)
        repo.commit("start", {"app/models.py": MODELS, "app/store.py": STORE, "app/views.py": VIEWS})
        # In load: it reads post itself, and is only on the way to log.
        store = STORE.replace("Post.query.all()", "Post.query.limit(9).all()")
        repo.commit("PRD-1 limit posts", {"app/store.py": store})
        views = VIEWS.replace("return load()", "return list(load())")
        repo.commit("PRD-2 list posts", {"app/views.py": views})
        models = MODELS.replace("primary_key=True)\n\n    def", "primary_key=True)\n"
                                "    title = db.Column(db.String)\n\n    def")
        repo.commit("PRD-10 titles", {"app/models.py": models})
        # A blank line and a method change neither the table nor its use.
        repo.commit("PRD-11 labels", {"app/models.py": models.replace(
            "    def label", "\n    def label").replace('"post"', '"a post"')})

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([*args, "--repo", str(self.root)])
        return code, out.getvalue()

    def ask(self, query: str) -> dict:
        return json.loads(self.run_cli("impact", query, "--json")[1])

    def test_a_requirement_changed_or_is_on_the_way(self):
        def found(key):
            answer = self.ask(key)
            return ({e["url"]: e["changed"] for e in answer["endpoints"]},
                    {t["name"]: (t["changed"], t["model"], t["how"]) for t in answer["tables"]})

        self.assertEqual(found("PRD-1"), ({"/posts": False}, {
            "post": (True, False, ["read"]), "log": (False, False, ["write"])}))
        self.assertEqual(found("PRD-2"), ({"/posts": True}, {
            "post": (False, False, ["read"]), "log": (False, False, ["write"])}))
        self.assertEqual(found("PRD-10"), ({}, {"post": (True, True, [])}))
        self.assertEqual(found("PRD-11"), ({}, {}))
        text = self.run_cli("impact", "PRD-1")[1]
        self.assertIn("没改过接口本身，但改过的函数会被这些接口走到：1 个\n  GET /posts（经过 load）", text)
        self.assertIn("没有查到它涉及的接口、任务、命令和表", self.run_cli("impact", "PRD-11")[1])

    def test_a_table(self):
        answer = self.ask("post")
        self.assertEqual([(r["url"], r["how"]) for r in answer["routes"]], [("/posts", ["read"])])
        self.assertEqual([(r["name"], r["changed"]) for r in answer["requirements"]],
                         [("PRD-10", True), ("PRD-1", True), ("PRD-2", False)])
        self.assertEqual(self.ask("table:post"), answer)
        self.assertIn("改过读写它的代码或模型的需求：2 条\n  PRD-10  titles",
                      self.run_cli("impact", "post")[1])
        self.assertEqual(self.run_cli("impact", "table:none")[0], 2)

    def test_what_a_change_may_reach(self):
        def urls(query):
            return [e["url"] for e in self.ask(query)["endpoints"]]

        self.assertEqual(urls("note"), ["/ping", "/posts"])
        self.assertEqual(urls("load"), ["/posts"])
        self.assertEqual(urls("Post"), ["/posts"])  # by its table
        self.assertEqual(urls("app/models.py"), ["/ping", "/posts"])
        self.assertIn("会受影响的接口：2 个\n  GET /ping（经过 note）",
                      self.run_cli("impact", "note")[1])

    def test_the_chain_names_them(self):
        text = self.run_cli("chain", "/posts")[1]
        self.assertIn("改过这个接口：1 条需求\n    PRD-2  list posts", text)
        self.assertIn("只改过它会走到的函数：1 条需求\n    PRD-1  limit posts（load）", text)
        self.assertRegex(text, r"→ load  app/store.py:4.*\[PRD-1\]")
        self.assertIn("PRD-10  titles", self.run_cli("chain", "post")[1])
        self.assertIn("写过这个函数的需求：\n  PRD-1  limit posts", self.run_cli("chain", "load")[1])
        self.assertIn("标出了 3 条相关需求", self.run_cli("chain")[1])
        self.assertIn("对不上需求编号", self.run_cli("chain", "--id", r"JOB-\d+")[1])

    def test_two_pages_that_lead_to_each_other(self):
        out, beside = self.root / "map.html", self.root / "sub dir" / "chain.html"
        beside.parent.mkdir()
        self.assertEqual(self.run_cli("trace", "--out", str(out), "--chain", str(beside))[0], 0)
        pages = [json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                      page.read_text(encoding="utf-8"), re.S)[1])
                 for page in (out, beside)]
        self.assertEqual(pages[0]["chain_page"], "sub%20dir/chain.html")
        self.assertEqual(pages[1]["trace_page"], "../map.html")
        self.assertEqual(pages[0]["web"]["routes"], [
            {"url": "GET /ping", "handler": "app/views.py:ping", "tables": {"log": ["write"]}},
            {"url": "GET /posts", "handler": "app/views.py:posts",
             "tables": {"log": ["write"], "post": ["read"]}}])
        self.assertNotIn("chains", pages[0])  # no source in this page
        self.assertEqual(pages[1]["routes"][1]["requirements"][0]["key"], "PRD-2")

    def test_the_map_leads_on_to_endpoints_and_tables(self):
        path = self.root / "goals.json"
        path.write_text(json.dumps({
            "entries": {}, "capabilities": [{"id": "p", "name": "Posts", "about": ""}],
            "requirements": {"PRD-1": {"capability": "p", "goal": "Load fast"}}}), encoding="utf-8")
        out, beside = self.root / "m.html", self.root / "c.html"
        self.run_cli("trace", "--map", str(path), "--out", str(out), "--chain", str(beside))
        page, chains = (json.loads(re.search(
            r'<script id="data" type="application/json">(.*?)</script>',
            p.read_text(encoding="utf-8"), re.S)[1]) for p in (out, beside))
        self.assertEqual(page["outline"]["problems"], [])  # the source may be left out
        self.assertEqual(page["files"]["app/store.py"]["way"], ["app/views.py", "app/store.py"])
        self.assertEqual(chains["capabilities"], {"p": "Posts"})
        self.assertEqual(chains["requirements"]["PRD-1"], {
            "name": "PRD-1", "title": "limit posts", "goal": "Load fast", "capability": "p"})
        self.assertNotIn("goal", chains["requirements"]["PRD-2"])

    def test_a_shallow_clone_names_no_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.repo.git("clone", "-q", "--depth", "1", f"file://{self.root}", tmp + "/c")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                main(["chain", "/posts", "--repo", tmp + "/c"])
                main(["impact", "post", "--repo", tmp + "/c"])
        self.assertNotIn("PRD-", out.getvalue())
        self.assertIn("浅克隆", err.getvalue())


class Loaded(unittest.TestCase):
    def test_files_a_framework_loads_are_reached(self):
        with tempfile.TemporaryDirectory() as tmp:
            Repo(Path(tmp)).commit("PRD-1 site", {
                "manage.py": "import os\nif __name__ == '__main__':\n"
                             "    os.environ['DJANGO_SETTINGS_MODULE'] = 'site1.settings'\n",
                "site1/settings.py": "ROOT_URLCONF = 'site1.urls'\nMIDDLEWARE = ['site1.mid.Login']\n",
                "site1/urls.py": "from django.urls import path\nfrom site1 import views\n"
                                 "urlpatterns = [path('a/', views.a)]\n",
                "site1/views.py": "def a(request): pass\n", "site1/mid.py": "class Login: pass\n",
                "site1/migrations/0001_first.py": "X = 1\n",
                "site1/management/commands/tidy.py": "class Command: pass\n",
                "site1/unused.py": "NAME = 'site1.dead.run'\n", "site1/dead.py": "def run(): pass\n",
                "reqkb.json": json.dumps({"entries": {"site1/management/commands/tidy.py": "Tidy"},
                                          "capabilities": [], "requirements": {}})})
            with contextlib.redirect_stdout(io.StringIO()):
                main(["trace", "--repo", tmp, "--out", tmp + "/t.html"])
            page = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                        Path(tmp, "t.html").read_text(encoding="utf-8"), re.S)[1])
        self.assertEqual({p.removeprefix("site1/"): page["outline"]["entries"].get(f["way"][0])
                          if f["way"] else None for p, f in page["files"].items()
                          if p.startswith("site1/")}, {
            "settings.py": "按名字加载", "urls.py": "网站接口", "views.py": "网站接口",
            "mid.py": "按名字加载", "migrations/0001_first.py": "数据库迁移",
            "management/commands/tidy.py": "Tidy", "unused.py": None, "dead.py": None})


class NoWeb(unittest.TestCase):
    def test_other_projects_hear_nothing_of_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            Repo(Path(tmp)).commit("PRD-1 add", {"a.py": "def f():\n    return 1\n"})
            for query in ("a.py", "f", "PRD-1"):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["impact", query, "--repo", tmp]), 0)
                self.assertNotIn("接口", out.getvalue())
            page = Path(tmp, "chain.html")
            with contextlib.redirect_stdout(out):
                main(["trace", "--repo", tmp, "--out", tmp + "/t.html", "--chain", str(page)])
            self.assertFalse(page.exists())


if __name__ == "__main__":
    unittest.main()
