"""Which code each requirement changed, from commits, and who uses it."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from reqkb.atoms import Snapshot, SnapshotError, build_snapshot
from reqkb.cli import main
from reqkb.trace import DEFAULT_PATTERN, exact_prefixes, key_of, read_commits, render_html, \
    requirement_of, title_of, trace

PATTERN = re.compile(DEFAULT_PATTERN, re.I)


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.path), "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str, files: dict[str, str]) -> str:
        for name, text in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


class Subjects(unittest.TestCase):
    def test_the_requirement_a_commit_belongs_to(self):
        for subject, expected in {
            "[PRD-31/T5] accept (#8)": "PRD-31",
            "feat(prd-32): T3 gate": "PRD-32",
            "feat: PRD-33/T3 write into the PRD-34 ledger": "PRD-33",
            "docs(prd-35): T1 design, apart from PRD-36/T2": "PRD-35",
            "Extend the PRD-34 ledger (PRD-33/T3)": "PRD-33",
            "PRD-37/T4 and PRD-38/PRD-39 keep apart": "PRD-37",
            "fix PRD-16 naming PRD-14": "PRD-16",
            "docs(prd): plan": None, "UPRD-3": None, "fix #12": None,
        }.items():
            with self.subTest(subject):
                found = requirement_of(subject, PATTERN)
                self.assertEqual(found and key_of(found), expected and key_of(expected))

    def test_spellings_of_one_id(self):
        self.assertEqual({key_of(n) for n in ("PRD-079", "prd 79", "prd079")}, {"PRD-79"})
        self.assertEqual(key_of("#12"), "#-12")
        self.assertEqual(key_of("0012"), "12")

    def test_titles(self):
        for subjects, expected in {
            ("feat(prd-1): T2 build", "docs(prd-1): T1 导出报表设计——按月汇总"): "导出报表",
            ("feat: PRD-2/T2 批量导入（3 例）", "docs: PRD-2/T1 设计（#5）"): "批量导入",
            ("docs: PRD-3/T1 设计——权限管理（x）",): "权限管理",
            ("[PRD-6] export: write CSV",): "export: write CSV",
            ("PRD-7 导出：加上表头（#9）",): "导出：加上表头",
            ("[PRD-8] api(auth): refuse old tokens (#9)",): "api(auth): refuse old tokens",
            ("[PRD-9] feat(api): add a limit",): "add a limit",
            ("PRD-4",): "PRD-4", ("Sort by name. Fixes PRD-5",): "Sort by name.",
        }.items():
            with self.subTest(expected):
                self.assertEqual(title_of([{"subject": s} for s in subjects], PATTERN), expected)


class Zeros(unittest.TestCase):
    """PRD-04 and PRD-004 are two; PRD-4 is a short way to write one."""

    def keys(self, *subjects: str, outline: dict | None = None) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            for subject in subjects:
                repo.commit(subject, {"a.txt": subject})
            exact = exact_prefixes(tmp, "HEAD", PATTERN, outline)
            return [c["req"] for c in reversed(read_commits(tmp, "HEAD", PATTERN, exact))]

    def test_two_series(self):
        self.assertEqual(self.keys("PRD-04 a", "PRD-004 b", "PRD-12 c", "PRD-012 d", "REQ-03 e", "REQ-3 f"),
                         ["PRD-04", "PRD-004", "PRD-12", "PRD-012", "REQ-3", "REQ-3"])

    def test_one_series_written_short_at_times(self):
        self.assertEqual(self.keys("PRD-079 a", "prd79 b", "PRD-5 c"), ["PRD-79", "PRD-79", "PRD-5"])

    def test_the_other_series_is_only_in_the_map(self):
        self.assertEqual(self.keys("PRD-04 a", outline={"requirements": {"PRD-004": {}}}), ["PRD-04"])


class MixedIds(unittest.TestCase):
    """The ways to write ids that docs/for-ai.md gives for PRD-12 beside #12."""

    def names(self, pattern: str) -> dict[str, str | None]:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            for subject in ("[PRD-12] export (#34)", "Bump a library (#35)", "Fix #36 (#37)",
                            "Fix a crash (#38)\n\nMore about it."):
                repo.commit(subject, {"a.txt": subject})
            repo.git("switch", "-q", "-c", "topic")
            repo.commit("tidy", {"b.txt": "b"})
            repo.git("switch", "-q", "main")
            repo.git("merge", "-q", "--no-ff", "-m", "Merge pull request #39 from me/topic", "topic")
            return {c["subject"].split(" (")[0]: c["req"]
                    for c in read_commits(tmp, "HEAD", re.compile(pattern, re.I))}

    def test_issue_numbers_without_those_of_pull_requests(self):
        guide = (Path(__file__).parent.parent / "docs" / "for-ai.md").read_text(encoding="utf-8")
        pattern = json.loads(re.search(r'^ *(\{"id": .*\})$', guide, re.M)[1])["id"]
        self.assertEqual(self.names(pattern), {
            "[PRD-12] export": "PRD-12", "Bump a library": None, "Fix #36": "#-36",
            "Fix a crash": None, "tidy": None})

    def test_pull_requests_count_when_asked_for(self):
        self.assertEqual(self.names(r"PRD-\d+|#\d+"), {
            "[PRD-12] export": "PRD-12", "Bump a library": "#-35", "Fix #36": "#-36",
            "Fix a crash": "#-38", "tidy": "#-39"})


class Trace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name) / "repo"
        root.mkdir()
        cls.repo = repo = Repo(root)
        repo.commit("start", {"app/__init__.py": "", "app/base.py": "def old():\n    return 1\n",
                              "gone.py": "x = 1\n",
                              "app/names.py": "NAME = 'app'\n", "app/style.css": "a {}\n"})
        repo.commit("feat: PRD-1/T1 store", {
            "app/first.py": "LIMIT = 3\n\n\ndef load():\n    return 1\n\n\ndef save():\n    return 2\n",
            "gone.py": "x = 2\n"})
        repo.commit("feat: PRD-2/T1 view beside PRD-1 </script><b>", {
            "app/view.py": "from .store import load\n\n\ndef show():\n    return load()\n"}
            | {"app/first.py": "LIMIT = 3\n\n\ndef load():\n    return 1\n\n\ndef save():\n    return 22\n"})
        repo.git("mv", "app/first.py", "app/store.py")
        repo.git("rm", "-q", "gone.py")
        repo.commit("rename", {
            "tests/test_view.py": "from app.view import show\n\n\ndef test_show():\n    assert show()\n",
            "tests/test_limit.py": "from store import LIMIT\n\n\ndef test_limit():\n    assert LIMIT\n"})
        repo.git("switch", "-q", "-c", "work/prd-1-t2")
        cls.by_branch = repo.commit("fix rounding", {"app/round.py": "def cut():\n    return 0\n"})
        repo.git("switch", "-q", "main")
        cls.apart = repo.commit("unrelated", {"notes.md": "# Notes\n"})
        repo.git("switch", "-q", "work/prd-1-t2")
        # Bringing main in must not give its commits to the branch.
        repo.git("merge", "-q", "--no-ff", "-m", "Merge branch 'main' into work/prd-1-t2", "main")
        repo.git("switch", "-q", "main")
        repo.git("merge", "-q", "--no-ff", "-m",
                 "Merge pull request #7 from me/work/prd-1-t2", "work/prd-1-t2")
        repo.git("switch", "-q", "-c", "topic")
        cls.by_title = repo.commit("add a name", {"app/use.py": "from app.names import NAME\n"})
        repo.git("switch", "-q", "main")
        repo.git("merge", "-q", "--no-ff", "-m", "Merge branch 'topic' for PRD-3", "topic")
        repo.git("switch", "-q", "-c", "other")
        cls.taken_in = repo.commit("more notes", {"notes.md": "# More notes\n"})
        repo.git("switch", "-q", "main")
        repo.git("merge", "-q", "--no-ff", "-m", "Merge branch 'other' into prd-4", "other")
        cls.db = str(Path(cls.tmp.name) / "atoms.sqlite")
        build_snapshot(str(repo.path), cls.db, repo_name="https://example.com/me/app")
        with Snapshot(cls.db) as snapshot:
            cls.data = trace(str(repo.path), snapshot)
        cls.commits = {c["sha"]: c for c in cls.data["commits"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def files_of(self, key: str) -> set[str]:
        return {p for c in self.commits.values() if c["req"] == key for p in c["paths"]}

    def definition(self, path: str, name: str) -> dict:
        return next(d for d in self.data["files"][path]["defs"] if d["name"] == name)

    def test_files_go_by_the_name_they_have_now(self):
        self.assertEqual(self.files_of("PRD-1"), {"app/store.py", "gone.py", "app/round.py"})
        self.assertEqual(self.files_of("PRD-2"), {"app/store.py", "app/view.py"})
        self.assertFalse(self.data["files"]["gone.py"]["now"])

    def test_a_requirement_only_mentioned_does_not_own_the_commit(self):
        commit = next(c for c in self.commits.values() if c["req"] == "PRD-2")
        self.assertEqual(commit["mentions"], ["PRD-1"])

    def test_branch_names_count_for_their_own_commits_only(self):
        self.assertEqual(self.commits[self.by_branch]["req"], "PRD-1")
        self.assertEqual(self.commits[self.by_branch]["merge"], "me/work/prd-1-t2")
        self.assertIsNone(self.commits[self.apart]["req"])

    def test_titles_of_merges_into_the_main_line_count(self):
        self.assertEqual(self.commits[self.by_title]["req"], "PRD-3")
        self.assertIsNone(self.commits[self.taken_in]["req"])

    def test_files_without_definitions_still_have_known_users(self):
        names = self.data["files"]["app/names.py"]
        self.assertTrue(names["read"])
        self.assertEqual([u["path"] for u in names["importers"]], ["app/use.py"])
        self.assertFalse(self.data["files"]["app/style.css"]["read"])

    def test_the_number_of_a_pull_request_can_be_the_id(self):
        with Snapshot(self.db) as snapshot:
            data = trace(str(self.repo.path), snapshot, pattern=r"#\d+")
        self.assertEqual([c["sha"] for c in data["commits"] if c["req"]], [self.by_branch])

    def test_requirements_with_lines_left_in_a_definition(self):
        self.assertEqual(self.definition("app/store.py", "load")["reqs"], ["PRD-1"])
        self.assertEqual(self.definition("app/store.py", "save")["reqs"], ["PRD-1", "PRD-2"])

    def test_users_and_tests(self):
        self.assertEqual([(u["path"], u["name"], u["test"])
                          for u in self.definition("app/store.py", "load")["users"]],
                         [("app/view.py", "show", False)])
        self.assertEqual([(u["path"], u["test"])
                          for u in self.definition("app/view.py", "show")["users"]],
                         [("tests/test_view.py", True)])

    def test_importers_include_constants_and_bare_names(self):
        self.assertEqual(self.data["files"]["app/store.py"]["importers"], [
            {"path": "app/view.py", "names": ["load"], "test": False},
            {"path": "tests/test_limit.py", "names": ["LIMIT"], "test": True}])

    def test_page_holds_the_data_and_nothing_can_end_its_script(self):
        page = render_html(self.data)
        text = re.search(r'type="application/json">(.*?)</script>', page, re.S)[1]
        self.assertEqual(json.loads(text), json.loads(json.dumps(
            {k: v for k, v in self.data.items() if k != "chains"} | {"web": None})))
        self.assertNotIn("<b>", text)

    def test_command_and_requirements_without_commits(self):
        kb = Path(self.tmp.name) / "kb"
        kb.mkdir()
        (kb / "index.json").write_text(json.dumps({
            "prd-1": {"files": ["a.py"]}, "prd-9": {"files": ["app/view.py"]}}))
        page = Path(self.tmp.name) / "page.html"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["trace", "--repo", str(self.repo.path), "--db", self.db,
                         "--out", str(page), "--kb", str(kb)])
        self.assertEqual(code, 0)
        self.assertIn("3 条需求", out.getvalue())
        self.assertIn('"predicted":[{"name":"prd-9","files":["app/view.py"]}]',
                      page.read_text(encoding="utf-8"))

    def test_unusable_patterns_are_refused(self):
        with Snapshot(self.db) as snapshot:
            for pattern in ("(", r"(PRD)-\d+", r"PRD", ""):
                with self.subTest(pattern), self.assertRaises(SnapshotError):
                    trace(str(self.repo.path), snapshot, pattern=pattern)


class Renames(unittest.TestCase):
    def test_a_name_used_again_for_another_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp))
            first, second = ("".join(f"{word} = {n}\n" for n in range(9)) for word in ("a", "b"))
            repo.commit("PRD-31 first", {"a.py": first})
            repo.git("mv", "a.py", "b.py")
            repo.commit("move", {})
            repo.commit("PRD-32 second", {"a.py": second})
            repo.git("mv", "a.py", "c.py")
            repo.commit("move again", {})
            paths = {c["req"]: c["paths"] for c in read_commits(tmp, "HEAD", PATTERN) if c["req"]}
        self.assertEqual(paths, {"PRD-31": ["b.py"], "PRD-32": ["c.py"]})


class Map(unittest.TestCase):
    """The hand-written map, checked against the commit, and what runs."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        (Path(cls.tmp.name) / "repo").mkdir()
        cls.repo = Repo(Path(cls.tmp.name) / "repo")
        cls.repo.commit("PRD-31/T1 export reports", {
            "app/__init__.py": "", "app/cli.py": "from app import export\n\ndef main():\n    export.save()\n",
            "app/export.py": '"""PRD-31/T1: writes reports.\n\nMore."""\n\ndef save():\n    return 1\n',
            "docs/31.md": "# PRD-31\n"})
        cls.repo.commit("PRD-32/T1 schedule reports", {
            "app/plan.py": "from app.export import save\n\ndef plan():\n    return save()\n",
            "docs/32.md": "# PRD-32\nIt calls the export of PRD-31.\nIt has 31 columns, unlike REQ-31/T1.\nOn top of 031/T1.\n"})
        cls.repo.commit("PRD-33/T1 check reports", {
            "app/check.py": 'def check():\n    return 1\n\nif __name__ == "__main__":\n    check()\n',
            "docs/33.md": "# PRD-33\n"})
        cls.repo.commit("PRD-34/T1 page", {"site/a.css": "a {}\n"})
        db = os.path.join(cls.tmp.name, "atoms.db")
        build_snapshot(str(cls.repo.path), db, repo_name="app")
        cls.snapshot = Snapshot(db).__enter__()
        cls.addClassCleanup(cls.snapshot.__exit__, None, None, None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def outline(self, **relation) -> dict:
        relation = {"to": "PRD-31", "why": "calls it", "lines": [2], **relation}
        return {"entries": {"app/cli.py": "app"},
                "capabilities": [{"id": "reports", "name": "Reports", "about": "All reports"}],
                "requirements": {"PRD-32": {"capability": "reports", "goal": "Send reports on time",
                                            "source": "docs/32.md", "relations": [relation]}}}

    def trace(self, outline: dict | None) -> dict:
        return trace(str(self.repo.path), self.snapshot, outline=outline)

    def test_how_the_program_reaches_a_file(self):
        files = self.trace(self.outline())["files"]
        self.assertEqual(files["app/export.py"]["way"], ["app/cli.py", "app/export.py"])
        self.assertEqual(files["app/__init__.py"]["way"], ["app/cli.py", "app/__init__.py"])
        self.assertEqual((files["app/plan.py"]["way"], files["app/plan.py"]["alone"]), ([], []))
        self.assertEqual((files["app/check.py"]["way"], files["app/check.py"]["alone"]),
                         ([], ["app/check.py"]))
        self.assertTrue(files["app/plan.py"]["program"])
        self.assertFalse(files["site/a.css"]["program"])

    def test_an_entry_point_deep_in_a_package(self):
        repo = Repo(Path(tempfile.mkdtemp(dir=self.tmp.name)))
        repo.commit("PRD-31/T1 commands", {
            "app/__init__.py": "", "app/commands/__init__.py": "",
            "app/commands/cli.py": "from app import service\nimport shared\n",
            "app/service.py": "A = 1\n", "app/unused.py": "B = 1\n", "shared.py": "C = 1\n",
            "other.py": "D = 1\n", "docs/31.md": "# PRD-31\n",
            "tools/report.py": "if __name__ == '__main__':\n    print(1)\n"})
        db = str(repo.path) + ".db"
        build_snapshot(str(repo.path), db, repo_name="app")
        with Snapshot(db) as snapshot:
            files = trace(str(repo.path), snapshot, outline={
                "entries": {"app/commands/cli.py": "app"}, "capabilities": [],
                "requirements": {}})["files"]
        self.assertEqual({p for p, f in files.items() if f["program"]},
                         {"app/__init__.py", "app/commands/__init__.py", "app/commands/cli.py",
                          "app/service.py", "app/unused.py", "shared.py", "tools/report.py"})

    def test_what_a_file_does_and_which_requirements_use_each_other(self):
        data = self.trace(None)
        self.assertEqual(data["files"]["app/export.py"]["about"], "writes reports.")
        self.assertIn({"from": "PRD-32", "to": "PRD-31", "files": [("app/plan.py", "app/export.py")]},
                      data["links"])
        self.assertNotIn("PRD-33", {link["from"] for link in data["links"]})
        self.assertIsNone(data["outline"])

    def test_requirements_that_meet_inside_one_file(self):
        repo = Repo(Path(tempfile.mkdtemp(dir=self.tmp.name)))
        load = "def load():\n    return 1\n"
        repo.commit("PRD-31/T1 load", {"app.py": load})
        show = load + "\n\ndef show():\n    return load()\n"
        repo.commit("PRD-32/T1 show", {"app.py": show})
        # Another line of the function is no use of load().
        repo.commit("PRD-33/T1 log", {"app.py": show.replace("show():\n", "show():\n    print(1)\n")})
        db = str(repo.path) + ".db"
        build_snapshot(str(repo.path), db, repo_name="app")
        with Snapshot(db) as snapshot:
            data = trace(str(repo.path), snapshot)
        self.assertEqual(data["links"], [{"from": "PRD-32", "to": "PRD-31",
                                          "files": [("app.py", "app.py")]}])

    def test_a_relation_quotes_the_lines_it_rests_on(self):
        relation, = self.trace(self.outline())["outline"]["requirements"]["PRD-32"]["relations"]
        self.assertEqual(relation, {"to": "PRD-31", "why": "calls it", "line": 2,
                                    "quote": ["It calls the export of PRD-31."]})

    def test_a_task_number_names_its_requirement(self):
        relation, = self.trace(self.outline(lines=[4]))["outline"]["requirements"]["PRD-32"]["relations"]
        self.assertEqual(relation["quote"], ["On top of 031/T1."])

    def test_what_no_longer_fits_the_repository_is_left_out(self):
        moved = self.outline()
        moved["requirements"]["PRD-32"]["source"] = "docs/no.md"
        for outline in [*(self.outline(lines=[n]) for n in (1, 3, 99)),
                        self.outline(to="PRD-99"), moved]:
            with self.subTest(outline):
                found = self.trace(outline)["outline"]
                self.assertEqual(found["requirements"]["PRD-32"]["relations"], [])
                self.assertEqual(len(found["problems"]), 1)
        unknown = self.outline()
        unknown["requirements"]["PRD-99"] = unknown["requirements"].pop("PRD-32")
        found = self.trace(unknown)["outline"]
        self.assertEqual((found["requirements"], len(found["problems"])), ({}, 1))
        self.assertEqual(self.trace(self.outline())["outline"]["problems"], [])

    def test_an_unusable_map_is_refused(self):
        wrong = self.outline()
        wrong["requirements"]["PRD-32"]["capability"] = "no"
        for outline in ({}, wrong, {**self.outline(), "entries": {"no.py": "no"}}):
            with self.subTest(outline), self.assertRaises(SnapshotError):
                self.trace(outline)


if __name__ == "__main__":
    unittest.main()
