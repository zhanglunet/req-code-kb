"""Asking for one file, function or requirement from the command line."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import cli
from reqkb.cli import main


class Impact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = Repo(self.root)
        self.repo.commit("PRD-31/T1 export reports", {
            "app/cli.py": "from app import export\n\ndef main():\n    export.save()\n",
            "app/export.py": '"""Writes reports."""\n\ndef save():\n    return 1\n',
            "docs/31.md": "# PRD-31\n"})
        self.repo.commit("PRD-32/T1 schedule", {
            "app/plan.py": "from app.export import save\n\ndef plan():\n    return save()\n",
            "tests/test_plan.py": "from app.plan import plan\n\ndef test_plan():\n    plan()\n",
            "docs/32.md": "# PRD-32\nUses PRD-31.\n"})
        self.map = {
            "entries": {"app/cli.py": "app"},
            "capabilities": [{"id": "r", "name": "Reports", "about": ""}],
            "requirements": {
                "PRD-31": {"capability": "r", "goal": "Export", "source": "docs/31.md"},
                "PRD-32": {"capability": "r", "goal": "Send on time", "source": "docs/32.md",
                           "relations": [{"to": "PRD-31", "why": "exports first", "lines": [2]}]}}}

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([*args, "--repo", str(self.root)])
        return code, out.getvalue()

    def ask(self, query: str) -> dict:
        return json.loads(self.run_cli("impact", query, "--json")[1])

    def use_map(self) -> None:
        self.repo.commit("add the map", {"reqkb.json": json.dumps(self.map)})

    def test_a_file(self):
        self.use_map()
        answer = self.ask("app/export.py")
        self.assertEqual([(r["name"], r["goal"], r["capability"]) for r in answer["requirements"]],
                         [("PRD-31", "Export", "Reports")])
        self.assertEqual(answer["state"], "on")
        self.assertEqual(answer["used_by"], {"tests": [], "code": [
            {"path": "app/cli.py", "uses": ["save"], "requirements": ["PRD-31"]},
            {"path": "app/plan.py", "uses": ["save"], "requirements": ["PRD-32"]}]})
        self.assertEqual(self.ask("export.py"), answer)
        text = self.run_cli("impact", "export.py")[1]
        self.assertIn("接进了程序", text)
        self.assertIn("  app/plan.py（save）  [PRD-32]", text)

    def test_a_function(self):
        answer = self.ask("save")
        self.assertEqual((answer["path"], answer["line"], answer["state"]), ("app/export.py", 3, None))
        self.assertEqual(self.ask("app/export.py:save"), answer)
        self.assertEqual([u["path"] for u in self.ask("plan")["used_by"]["tests"]],
                         ["tests/test_plan.py"])

    def test_a_requirement(self):
        self.use_map()
        answer = self.ask("prd31")
        self.assertEqual((answer["name"], answer["goal"], answer["state"]), ("PRD-31", "Export", "on"))
        self.assertEqual([u["path"] for u in answer["used_by"]["code"]], ["app/plan.py"])
        self.assertEqual(answer["related"],
                         [{"from": "PRD-32", "to": "PRD-31", "why": "exports first"}])
        self.assertEqual(self.ask("PRD-32")["state"], "off")

    def test_a_method_of_an_object_whose_class_is_not_known(self):
        self.repo.commit("PRD-33 groups", {
            "app/group.py": "class Group:\n    @property\n    def members(self):\n        return []\n\n"
                            "    def size(self):\n        return len(self.members)\n",
            "app/send.py": "class Send:\n    def run(self):\n        # not self.group.members\n"
                           "        return (self.group\n                .members)\n",
            "app/other.py": "import members_of\nfrom app import team\n\n\nclass Other:\n"
                            "    def members(self):\n        return members_of.members\n\n"
                            "    def all(self):\n        return self.members() + team.members()\n",
            "app/team.py": "def members():\n    return []\n",
            "tests/test_group.py": "def test_group(group):\n    assert group.members == []\n"})
        answer = self.ask("Group.members")
        self.assertEqual((answer["used_by"], answer["same_file"]),
                         ({"code": [], "tests": []}, ["Group", "Group.size"]))
        self.assertEqual(answer["maybe_used_by"], {
            "code": [{"path": "app/send.py", "lines": [5], "requirements": ["PRD-33"]}],
            "tests": [{"path": "tests/test_group.py", "lines": [2], "requirements": ["PRD-33"]}]})
        text = self.run_cli("impact", "Group.members")[1]
        self.assertIn("可能用到它的代码：1 个文件\n  app/send.py:5  [PRD-33]\n", text)
        self.assertIn("只是名字相同", text)
        # A function is not looked for this way, nor is a method without such places.
        for name in ("app/team.py:members", "Group.size"):
            self.assertEqual(self.ask(name)["maybe_used_by"], {"code": [], "tests": []})
            self.assertNotIn("可能用到", self.run_cli("impact", name)[1])

    def test_a_method_the_call_chains_find(self):
        self.repo.commit("PRD-33 groups", {
            "app/group.py": "class Group:\n    @property\n    def members(self):\n        return []\n\n"
                            "    def names(self):\n        return self.members\n"})
        self.repo.commit("PRD-34 page", {
            "app/web.py": "from flask import Flask\nfrom app.group import Group\n\napp = Flask(__name__)\n\n\n"
                          "def show(group: Group):\n    return group.members + group.names()\n\n\n"
                          "@app.route('/')\ndef home():\n    return show(Group())\n"})
        users = [{"path": "app/web.py", "uses": ["Group.members"], "requirements": ["PRD-34"]}]
        answer = self.ask("Group.members")
        self.assertEqual((answer["used_by"]["code"], answer["same_file"]), (users, ["Group", "Group.names"]))
        self.assertEqual(answer["maybe_used_by"], {"code": [], "tests": []})
        for query in ("PRD-33", "app/group.py"):
            self.assertIn("Group.members", self.ask(query)["used_by"]["code"][0]["uses"])

    def test_code_outside_the_program(self):
        self.repo.commit("PRD-33 tool", {"lib/unused.py": "def useful():\n    return 1\n"})
        self.repo.commit("PRD-34 words", {"docs/34.md": "# PRD-34\n"})
        self.use_map()
        for query, state in {"lib/unused.py": "apart", "useful": "apart", "PRD-33": "apart",
                             "PRD-34": "nil", "docs/34.md": None, "test_plan": None}.items():
            with self.subTest(query):
                self.assertEqual(self.ask(query)["state"], state)

    def test_code_that_is_not_analysed(self):
        self.repo.commit("PRD-35 total", {
            "web/total.ts": "export const total = 1;\n", "web/broken.py": "def (:\n",
            "docs/35.md": "# PRD-35\n"})
        self.repo.commit("PRD-36 style", {"web/a.css": "a {}\n", "web/a.json": "{}\n"})
        self.repo.commit("PRD-37 both", {
            "web/total.ts": "export const total = 2;\n", "app/cli.py":
            "from app import export\n\ndef main():\n    return export.save()\n"})
        self.use_map()
        answer = self.ask("PRD-35")
        self.assertEqual((answer["state"], answer["not_analysed"]),
                         ("unread", ["web/broken.py", "web/total.ts"]))
        text = self.run_cli("impact", "PRD-35")[1]
        self.assertIn("代码没有分析", text)
        self.assertNotIn("0 个文件", text)
        self.assertNotIn("不含程序代码", text)
        self.assertEqual(self.ask("PRD-36")["state"], "nil")
        # What is known of the Python part is still told.
        self.assertEqual((self.ask("PRD-37")["state"], self.ask("PRD-37")["not_analysed"]),
                         ("on", ["web/total.ts"]))
        text = self.run_cli("impact", "PRD-37")[1]
        self.assertIn("有 1 个代码文件没有分析", text)
        self.assertIn("用到它的代码", text)
        self.assertEqual((self.ask("web/total.ts")["analysed"], self.ask("web/total.ts")["state"]),
                         (False, None))
        page = str(self.root.parent / (self.root.name + ".html"))
        self.addCleanup(os.remove, page)
        self.assertIn("有 2 个代码文件没有分析", self.run_cli("trace", "--out", page)[1])

    def test_ids_told_apart_by_their_zeros(self):
        self.repo.commit("PRD-04 old", {"lib/old.py": "def old():\n    return 1\n"})
        self.repo.commit("PRD-004 new", {"lib/new.py": "def new():\n    return 1\n",
                                         "docs/4.md": "# PRD-004\nReplaces PRD-04.\n"})
        self.map["requirements"]["PRD-004"] = {
            "capability": "r", "goal": "New", "source": "docs/4.md",
            "relations": [{"to": "PRD-04", "why": "replaces it", "lines": [2]}]}
        self.use_map()
        self.assertEqual([f["path"] for f in self.ask("PRD-04")["files"]], ["lib/old.py"])
        answer = self.ask("PRD-004")
        self.assertEqual(([f["path"] for f in answer["files"]], answer["goal"], answer["related"]),
                         (["lib/new.py", "docs/4.md"], "New",
                          [{"from": "PRD-004", "to": "PRD-04", "why": "replaces it"}]))
        self.assertEqual(sorted(self.ask("PRD-4")["candidates"]), ["PRD-004", "PRD-04"])

    def test_a_question_waits_for_a_long_one(self):
        """However long the first takes, longer than SQLite waits."""
        trace, running, most = cli.trace, [], []

        def slow(*args, **options):
            running.append(1)
            most.append(len(running))
            time.sleep(0.5)
            try:
                return trace(*args, **options)
            finally:
                running.pop()

        with mock.patch("reqkb.cli.trace", slow), mock.patch("reqkb.atoms.LOCK_TIMEOUT", 0.05), \
                ThreadPoolExecutor() as pool, contextlib.redirect_stdout(io.StringIO()):
            asked = [pool.submit(main, ["impact", query, "--repo", str(self.root)])
                     for query in ("save", "plan", "app/plan.py")]
            self.assertEqual([a.result() for a in asked], [0, 0, 0])
        # The others take what the first one found.
        self.assertEqual(most, [1])

    def test_questions_at_the_same_time(self):
        script = [sys.executable, "-m", "reqkb", "impact", "save", "--repo", str(self.root)]
        where = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        running = [subprocess.Popen(script, cwd=where, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE) for _ in range(4)]
        for process in running:
            self.assertEqual((process.communicate()[1], process.returncode), (b"", 0))
        self.assertEqual(list((self.root / ".reqkb").glob("*.tmp")), [])

    def test_an_index_of_another_commit_is_not_taken(self):
        first = self.repo.git("rev-parse", "HEAD~1")
        build, calls = cli.build_snapshot, []

        def overtaken(repo, db, **options):
            build(repo, db, **options)
            calls.append(options["commit"])
            if len(calls) == 1:
                build(repo, db, **options | {"commit": first})

        with mock.patch("reqkb.cli.build_snapshot", overtaken):
            answer = self.ask("app/plan.py")
        self.assertEqual((answer["exists"], len(calls)), (True, 2))
        self.assertNotEqual(answer["commit"], first)

    def test_an_unclear_question(self):
        self.repo.commit("again", {"app/other.py": "def save():\n    return 2\n"})
        code, text = self.run_cli("impact", "save")
        self.assertEqual(code, 2)
        self.assertIn("app/export.py:save", text)
        self.assertIn("app/other.py:save", text)
        self.assertEqual(self.run_cli("impact", "PRD-99")[0], 2)

    def test_the_next_question_reuses_the_trace_until_something_changes(self):
        self.ask("save")
        with mock.patch("reqkb.cli.trace", side_effect=AssertionError("traced again")):
            self.ask("plan")
            with self.assertRaises(AssertionError):
                self.run_cli("impact", "plan", "--id", r"T\d+")
        self.use_map()
        self.assertEqual(self.ask("save")["state"], "on")
        # Nothing of it shows up as a change of the project.
        self.assertEqual(self.repo.git("status", "--porcelain"), "")

    def test_another_python_reads_the_code_again(self):
        self.ask("PRD-31")
        with mock.patch("reqkb.records.platform.python_version", return_value="3.99.0"), \
                mock.patch("reqkb.cli.trace", wraps=cli.trace) as made:
            self.ask("PRD-31")
            self.ask("PRD-31")
        self.assertEqual(made.call_count, 1)

    def test_the_map_can_say_how_ids_are_written(self):
        self.repo.commit("JOB-7 rename", {"app/other.py": "X = 1\n"})
        (self.root / "reqkb.json").write_text(json.dumps({"id": r"JOB-\d+"}), encoding="utf-8")
        self.assertEqual([r["name"] for r in self.ask("app/other.py")["requirements"]], ["JOB-7"])
        self.assertEqual(self.ask("app/export.py")["requirements"], [])

    def test_the_map_of_a_repository_without_a_working_tree(self):
        self.use_map()
        with tempfile.TemporaryDirectory() as tmp:
            bare = os.path.join(tmp, "bare.git")
            self.repo.git("clone", "-q", "--bare", str(self.root), bare)
            for repo in (bare, "file://" + bare):
                out = io.StringIO()
                with self.subTest(repo), contextlib.redirect_stdout(out):
                    main(["impact", "PRD-31", "--json", "--repo", repo,
                          "--db", os.path.join(tmp, "atoms.sqlite")])
                    self.assertEqual(json.loads(out.getvalue())["goal"], "Export")

    def test_from_a_folder_inside_the_project(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root / "app")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["impact", "app/export.py"]), 0)
        self.assertTrue((self.root / ".reqkb" / "atoms.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
