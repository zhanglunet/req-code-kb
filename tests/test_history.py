"""Files found by what earlier commits said.

    python3 tests/test_history.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.history import History, is_cut_short, nearest, read_history  # noqa: E402
from reqkb.parse import parse_repo  # noqa: E402
from reqkb.render import render_manifest, render_page  # noqa: E402
from reqkb.retrieve import build_context  # noqa: E402

TITLE = "Invoices are rounded wrongly for Swiss customers"
ISSUE = f"{TITLE}\n\nSee the attached screenshot.\n"
GIT = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "repo")
        self.git("init", "-q", "-b", "main", self.root, at=folder.name)
        # Enough other files that share words with the issue to fill a page.
        self.commit("start", {
            "app/ledger.py": "def quantize(amount):\n    return amount\n",
            "app/other.py": "def run():\n    return 1\n",
            **{f"app/customers_{n}.py": f"def customers_{n}():\n    return 'attached screenshot'\n" for n in range(14)}})

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", at or self.root, *GIT, *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, sources):
        for name, text in sources.items():
            path = os.path.join(self.root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def touch(self, message, *paths):
        """A commit that adds a line to each of the files."""
        def text(path):
            with open(os.path.join(self.root, path), encoding="utf-8") as fh:
                return fh.read()
        return self.commit(message, {path: text(path) + "\n# more\n" for path in paths})

    def read(self, root=None, **limits):
        root = root or self.root
        return read_history(root, set(parse_repo(root)), **limits)

    def told(self, history):
        return [(change.title, change.files) for change in history.changes]

    def test_words_that_only_a_commit_has_bring_in_the_file(self):
        sha = self.touch("Round Swiss invoices to five cents (#12)", "app/ledger.py")
        files = parse_repo(self.root)
        without = build_context(files, "x", ISSUE)
        self.assertNotIn("app/ledger.py", without.file_paths())
        ctx = build_context(files, "x", ISSUE, history=self.read())
        self.assertIn("app/ledger.py", ctx.file_paths())
        self.assertEqual(ctx.file_paths()[:-1], without.file_paths())
        self.assertEqual(ctx.by_history, {"app/ledger.py"})
        page = render_page(ctx, "https://example.com/r", "main", "x.md", [])
        self.assertRegex(page, r"app/ledger\.py\]\([^)]*\) \| 历史提交相近 \|")
        self.assertIn(f"[{sha[:7]}](https://example.com/r/commit/{sha}) Round Swiss invoices to five cents (#12)", page)
        found = [json.loads(line) for line in render_manifest(ctx, "", {}, "now").splitlines()]
        entry = next(row for row in found if row.get("path") == "app/ledger.py")
        self.assertEqual((entry["reason"], entry["history"]), ("history", [sha[:7]]))
        # The rest of the output is what it was.
        self.assertFalse(any("history" in row for row in found if row is not entry))

    def test_the_same_twice(self):
        self.touch("Round Swiss invoices", "app/ledger.py", "app/other.py")
        self.touch("Swiss customers have invoices", "app/other.py")
        pages = []
        for seed in ("1", "2"):
            out = os.path.join(self.root, "..", f"kb{seed}")
            req = os.path.join(self.root, "..", "req.md")
            with open(req, "w", encoding="utf-8") as fh:
                fh.write(ISSUE)
            subprocess.run([sys.executable, "-m", "reqkb", "build", "--repo", self.root, "--req", req,
                            "--kb", out, "--yes"], check=True, capture_output=True,
                           cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           env={**os.environ, "PYTHONHASHSEED": seed})
            with open(os.path.join(out, "requirements", "req.md"), encoding="utf-8") as fh:
                pages.append(fh.read())
        self.assertIn("历史提交相近", pages[0])
        self.assertEqual(*pages)

    def test_nothing_changes_without_a_title_or_at_the_lightest_level(self):
        self.touch("Round Swiss invoices", "app/ledger.py")
        files, history = parse_repo(self.root), self.read()
        for text, level in ((ISSUE, "vibe"), (f"# x\n\n{ISSUE}", "full")):
            with_it = build_context(files, "x", text, level=level, history=history)
            without = build_context(files, "x", text, level=level)
            self.assertEqual(with_it.files, without.files)
            self.assertEqual(render_page(with_it, "", "", "", []), render_page(without, "", "", "", []))
        self.assertEqual(build_context(files, "x", ISSUE, history=History()).files,
                         build_context(files, "x", ISSUE).files)

    def test_a_renamed_file_keeps_its_history(self):
        self.touch("Round Swiss invoices", "app/ledger.py")
        self.git("mv", "app/ledger.py", "app/books.py")
        self.commit("Rename", {})
        # Another file takes the old name, and what was said is not about it.
        self.commit("New ledger", {"app/ledger.py": "class Ledger:\n    pages = 3\n"})
        self.assertEqual(self.told(self.read()), [
            ("New ledger", ("app/ledger.py",)), ("Rename", ("app/books.py",)),
            ("Round Swiss invoices", ("app/books.py",))])

    def test_a_deleted_file_is_counted_and_left_out(self):
        self.touch("Round Swiss invoices", "app/ledger.py", "app/other.py")
        self.git("rm", "-q", "app/ledger.py")
        self.commit("Remove", {})
        history = self.read()
        self.assertEqual(self.told(history), [("Round Swiss invoices", ("app/other.py",))])
        self.assertEqual(history.lost, 2)

    def test_changes_to_many_files_are_left_out(self):
        self.touch("Swiss", *(f"app/customers_{n}.py" for n in range(4)))
        self.assertEqual(self.read(max_files=3), History([], broad=1))
        self.assertEqual(len(self.read(max_files=4).changes), 1)

    def test_no_more_commits_than_asked(self):
        for number in range(4):
            self.touch(f"Change {number}", "app/other.py")
        self.assertEqual([change.title for change in self.read(max_commits=2).changes], ["Change 3", "Change 2"])

    def test_a_pull_request_counts_once_with_its_title(self):
        self.git("switch", "-qc", "topic")
        self.touch("wip", "app/ledger.py")
        self.touch("more wip", "app/other.py")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "topic", "-m",
                 "Merge pull request #7 from me/topic\n\nRound Swiss invoices\n\nCo-authored-by: A <a@example.com>")
        self.assertEqual(self.told(self.read()), [("Round Swiss invoices", ("app/ledger.py", "app/other.py"))])
        self.assertNotIn("example.com", self.read().changes[0].text)

    def test_a_merge_without_a_title_is_told_by_its_commits(self):
        self.git("switch", "-qc", "topic")
        self.touch("Round Swiss invoices", "app/ledger.py")
        self.git("switch", "-q", "main")
        self.touch("Run", "app/other.py")
        self.git("merge", "-q", "--no-ff", "topic", "-m", "Merge branch 'topic'")
        # Renamed later on the main line: that holds for the branch too.
        self.git("mv", "app/ledger.py", "app/books.py")
        self.commit("Rename", {})
        self.assertEqual(sorted(self.told(self.read())), [
            ("Rename", ("app/books.py",)), ("Round Swiss invoices", ("app/books.py",)), ("Run", ("app/other.py",))])

    def test_a_file_renamed_on_the_main_line_before_the_merge(self):
        self.git("switch", "-qc", "topic")
        self.touch("Round Swiss invoices", "app/ledger.py")
        self.git("mv", "app/other.py", "app/runner.py")
        self.commit("Rename on the branch", {})
        self.touch("Run twice", "app/runner.py")
        self.git("switch", "-q", "main")
        self.git("mv", "app/ledger.py", "app/books.py")
        self.commit("Rename", {})
        self.git("merge", "-q", "--no-ff", "topic", "-m", "Merge branch 'topic'")
        self.assertEqual(sorted(self.told(self.read())), [
            ("Rename", ("app/books.py",)),
            ("Rename on the branch", ("app/runner.py",)), ("Round Swiss invoices", ("app/books.py",)),
            ("Run twice", ("app/runner.py",))])

    def test_a_computer_without_git(self):
        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(self.read(), History())
            self.assertFalse(is_cut_short(self.root))

    def test_only_what_led_to_the_commit_checked_out(self):
        self.touch("Run", "app/other.py")
        before = self.git("rev-parse", "HEAD")
        self.touch("Round Swiss invoices", "app/ledger.py")
        self.git("checkout", "-q", before)
        self.assertEqual(self.told(self.read()), [("Run", ("app/other.py",))])

    def test_a_folder_of_a_repository(self):
        self.touch("Round Swiss invoices", "app/ledger.py")
        self.assertEqual(self.told(self.read(os.path.join(self.root, "app"))),
                         [("Round Swiss invoices", ("ledger.py",))])

    def test_no_history_to_read(self):
        self.touch("Round Swiss invoices", "app/ledger.py")
        around = os.path.dirname(self.root)
        shallow = os.path.join(around, "shallow")
        self.git("clone", "-q", "--depth", "1", "file://" + self.root, shallow, at=around)
        fresh, plain = os.path.join(around, "fresh"), os.path.join(around, "plain")
        self.git("init", "-q", fresh, at=around)
        os.mkdir(plain)
        for root in (shallow, fresh, plain):
            self.assertEqual(self.read(root), History(), root)
        # A hint only where history could be had.
        req = os.path.join(around, "req.md")
        with open(req, "w", encoding="utf-8") as fh:
            fh.write(ISSUE)
        for root, hinted in ((shallow, True), (plain, False)):
            done = subprocess.run([sys.executable, "-m", "reqkb", "build", "--repo", root, "--req", req,
                                   "--kb", os.path.join(around, "kb"), "--yes"], check=True, capture_output=True,
                                  text=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            self.assertEqual("没有读到以前的提交" in done.stderr, hinted, done.stderr)

    def test_tests_and_documents_are_not_what_to_change(self):
        self.commit("Round Swiss invoices", {"tests/test_ledger.py": "def test_a():\n    assert 1\n",
                                             "docs/a.md": "# A\n", "app/ledger.py": "def quantize():\n    pass\n"})
        self.assertEqual(list(nearest(parse_repo(self.root), self.read(), TITLE, 5)), ["app/ledger.py"])


if __name__ == "__main__":
    unittest.main()
