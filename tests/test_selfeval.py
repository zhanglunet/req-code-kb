"""The scores of the self-evaluation are counted right (docs/self-eval.md)."""

import contextlib
import gzip
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb.cli import main

HERE = ROOT / "tools" / "selfeval"
spec = importlib.util.spec_from_file_location("selfeval_score", HERE / "score.py")
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)

APP = '''\
import sqlite3
from functools import wraps
from flask import Flask

app = Flask(__name__)
db = sqlite3.connect("x")


def logged(f):
    @wraps(f)
    def wrapper(*args):
        return f(*args)
    return wrapper


@logged
def load():
    return db.execute("SELECT * FROM post")


@app.route("/posts")
def posts():
    return load()


@app.route("/posts/<int:id>", methods=["POST"])
def save(id):
    db.execute("INSERT INTO post VALUES (1)")
    db.execute("DELETE FROM draft")
    return getattr(app, "name")
'''


def at(text: str) -> int:
    return APP[:APP.index(text)].count("\n") + 1


class Scores(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name) / "app"
        root.mkdir()
        commit = Repo(root).commit("start", {"app.py": APP})
        out = Path(tmp.name) / "facts.jsonl"
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(["export", "--system", "s", "--release", "1", "--commit", commit,
                         "--repo", str(root), "--out", str(out)])
        assert code == 0
        cls.said = score.Said(out, root)
        everything = {"app.py": [[1, APP.count("\n")]]}
        load, wrapper = at("@logged\ndef load"), at("@wraps")
        cls.truth = {
            "by": "run", "lines": everything,
            "routes": [["GET", "/posts", True], ["GET", "/hidden", True], ["GET", "/static/<path:name>", False]],
            "served": [
                {"method": "GET", "route": "/posts", "tables": [["read", "post", True], ["read", "user", False]],
                 "lines": everything},
                {"method": "POST", "route": "/posts/<int:id>", "tables": [["write", "post", True]],
                 "lines": everything},
                {"method": "GET", "route": "/hidden", "tables": [["read", "post", True]], "lines": {}}],
            "calls": [["app.py", at("return load()"), "app.py", wrapper, "logged.<locals>.wrapper", True],
                      ["app.py", at("return f("), "app.py", load, "load", True],
                      ["app.py", at("return getattr"), "app.py", load, "load", True]]}
        cls.found, cls.examples = score.compare(cls.truth, cls.said)

    def test_routes(self):
        # POST /posts/{} is not among the real ones.
        self.assertEqual(self.found["routes"], {"found": 1, "real": 2, "wrong": 1})
        self.assertEqual(self.examples["routes missed"], ["GET /hidden"])

    def test_tables(self):
        found = self.found["tables"]
        # The tables of an endpoint that is not found are missed too.
        self.assertEqual((found["real"], found["sure"], found["missed"], found["own real"]), (4, 2, 2, 3))
        self.assertEqual((found["writes real"], found["writes found"]), (1, 1))
        # The line that deletes from draft ran, and draft was not touched.
        self.assertEqual((found["said seen"], found["said doubtful"]), (2, 1))

    def test_tables_by_distance_from_the_handler(self):
        # posts > load reads post; the ORM read user by itself; save writes
        # post; nothing is known of /hidden.
        marks = score.label(self.truth, self.said)
        self.assertEqual(marks, ["1p", "0", "s"])
        self.assertEqual(self.found["layers"], {
            "0": {"real": 1, "sure": 1, "maybe": 0, "missed": 0},
            "1": {"real": 1, "sure": 1, "maybe": 0, "missed": 0},
            "2": {"real": 0, "sure": 0, "maybe": 0, "missed": 0},
            "3+": {"real": 0, "sure": 0, "maybe": 0, "missed": 0},
            "∞": {"real": 2, "sure": 0, "maybe": 0, "missed": 2}})
        # Kept marks are used as they are, so that two versions can be compared.
        kept = score.compare(self.truth, self.said, ["2p", "0", "n"])[0]["layers"]
        self.assertEqual((kept["1"]["real"], kept["2"]["sure"], kept["∞"]["missed"]), (0, 1, 2))

    def test_the_table_of_layers_compares_both_sides(self):
        now, project = {"p": self.found}, [{"name": "p", "use": "development"}]
        self.assertIn("| 1 | development | 1 | 1 (100.0%) | 0 (0.0%) | 0 (0.0%) |", score.layer_table(now, now, project))
        old = {"p": {"layers": {**self.found["layers"], "1": {"real": 1, "sure": 0, "maybe": 0, "missed": 1}}}}
        self.assertIn("| 1 | development | 1 | 0 (0.0%) → **1 (100.0%)** |", score.layer_table(now, old, project))

    def test_not_run_is_not_wrong(self):
        truth = {**self.truth, "served": [{**s, "lines": {}} for s in self.truth["served"]]}
        found = score.compare(truth, self.said)[0]["tables"]
        self.assertEqual((found.get("said doubtful", 0), found["said untested"]), (0, 1))

    def test_calls(self):
        # posts > wrapper > load is told as posts > load, which is right.
        found = self.found["calls"]
        self.assertEqual((found["real"], found["sure"], found["missed"], found.get("said doubtful", 0)),
                         (2, 1, 1, 0))
        self.assertEqual(found["said seen"], 1)

    def test_a_call_of_something_reqkb_does_not_know(self):
        calls = [["app.py", at("return load()"), "app.py", 1, name, True] for name in ("gone", "x.<locals>.<lambda>")]
        found = score.compare({**self.truth, "calls": calls}, self.said)[0]["calls"]
        self.assertEqual((found["real"], found["missed"]), (1, 1))

    def test_compiler(self):
        line, load = at("return load()"), at("def load")
        truth = {"by": "compiler", "calls": [["app.py", line, line, "app.py", load, "load", "function"]]}
        self.assertEqual(score.compare(truth, self.said)[0]["calls"]["sure"], 1)

    def test_plain(self):
        for route, plain in (("/a/<int:id>/", "/a/{}/"), ("/a/{id}", "/a/{}"),
                             ("/api/^(?P<pk>[^/.]+)/$", "/api/{}/")):
            self.assertEqual(score.plain(route), plain)

    def test_worse(self):
        before = {"tables": {"sure": 5, "missed": 2}}
        self.assertEqual(score.worse("p", {"tables": {"sure": 5, "missed": 1}, "seconds": 3}, before), [])
        self.assertEqual(len(score.worse("p", {"tables": {"sure": 4, "missed": 3}, "seconds": 3}, before)), 2)
        self.assertEqual(score.worse("p", {"error": "timeout"}, before), ["p: timeout"])


class Kept(unittest.TestCase):
    def test_projects(self):
        projects = json.loads((HERE / "repos.json").read_text(encoding="utf-8"))
        results = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
        layers = json.loads((HERE / "layers.json").read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in projects], list(results))
        for p in projects:
            self.assertIn(p["use"], ("development", "held-out"))
            self.assertEqual("layers" in results[p["name"]], "tables" in results[p["name"]])
            with gzip.open(HERE / "truth" / f"{p['name']}.json.gz", "rt", encoding="utf-8") as f:
                truth = json.load(f)
            self.assertEqual(truth["commit"], p["commit"], p["name"])
            if truth["by"] == "run":  # one mark for each table of each request
                self.assertEqual(layers[p["name"]]["commit"], p["commit"])
                self.assertEqual([len(marks) for marks in layers[p["name"]]["hops"]],
                                 [len({t for _, t, _ in served["tables"]}) for served in truth["served"]])


if __name__ == "__main__":
    unittest.main()
