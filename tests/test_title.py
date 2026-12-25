"""Files found by the title of a requirement.

    python3 tests/test_title.py
"""

import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.atoms import Snapshot, build_snapshot  # noqa: E402
from reqkb.parse import parse_repo  # noqa: E402
from reqkb.render import render_manifest, render_page  # noqa: E402
from reqkb.retrieve import build_context, tokenize  # noqa: E402
from reqkb.topic import Words, nearest, title_of  # noqa: E402

TREE_SITTER = all(map(find_spec, ("tree_sitter", "tree_sitter_javascript", "tree_sitter_sql")))

TITLE = "Calendar export drops recurring events"
NAMES = [f"helper_{word}" for word in
         ("alpha", "bravo", "delta", "gamma", "kappa", "lambda", "omega", "sigma", "theta",
          "zeta", "iota", "rho")]
# The pasted script names a function of every noise file, and shares the
# words of its body; only the title speaks of what calendar.py does.
SCRIPT = "\n".join(f"{name}(socket, payload, buffer)" for name in NAMES)
ISSUE = f"{TITLE}\n\nIt fails.\n\n```\n{SCRIPT}\n```\n"


def noise(name):
    return f"def {name}(socket, payload, buffer):\n    return socket, payload, buffer\n"


SOURCES = {
    "app/calendar.py": 'def a():\n    return 1\n\n\ndef b():\n    return 1\n\n\n'
                       'def c():\n    return 1\n\n\n'
                       'def export_calendar(events):\n'
                       '    """Write recurring events."""\n    return list(events)\n',
    "tests/test_calendar.py": "def test_export_calendar_recurring_events():\n    assert 1\n",
    **{f"app/{name}.py": noise(name) for name in NAMES},
}


class TitleTest(unittest.TestCase):
    def files(self, sources=SOURCES):
        with tempfile.TemporaryDirectory() as root:
            for name, text in sources.items():
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            return parse_repo(root)

    def test_what_counts_as_a_title(self):
        for text, title in {
            ISSUE: TITLE,
            "\n\n# Fix the export #\n\nbody": "Fix the export",
            "# req-1 修复日历导出丢失事件": "req-1 修复日历导出丢失事件",
            "# 日历导出丢失重复事件\n": "日历导出丢失重复事件",
            # Only an id, a section, or no title at all.
            "# req-1\n\n## 背景\n\nCalendar export": None,
            "# other-id\n\nCalendar export": None,
            "# req 1\n": None,
            "# 需求背景\n": None,
            "## Steps to reproduce\n": None,
            "```\nexport calendar\n```": None,
            "```python title=x\nexport calendar\n```": None,
            "<!-- please search first -->\n": None,
            "word " * 100: None,
            "--- ---\n": None,
            "": None,
        }.items():
            self.assertEqual(title_of("req-1", text), title, text[:40])

    def test_the_title_brings_in_a_file_that_logs_push_out(self):
        files = self.files()
        without = build_context(files, "x", f"# x\n\n{ISSUE.partition(TITLE)[2]}")
        self.assertNotIn("app/calendar.py", without.file_paths())
        ctx = build_context(files, "x", ISSUE)
        self.assertEqual(ctx.file_paths().index("app/calendar.py"), 2)
        self.assertEqual(ctx.file_paths()[:2], without.file_paths()[:2])
        self.assertEqual(ctx.by_title, {"app/calendar.py"})
        entry = ctx.files[2]
        self.assertEqual(entry["symbols"][0]["name"], "export_calendar")
        page = render_page(ctx, "https://example.com/r", "main", "x.md", [])
        self.assertRegex(page, r"app/calendar\.py\]\([^)]*\) \| 标题相近 \|")
        manifest = render_manifest(ctx, "", {}, "now")
        self.assertEqual(manifest.count('"reason":"title"'), 1)

    def test_a_file_already_ahead_is_not_moved_down(self):
        issue = f"{TITLE}\n\nSee `export_calendar` in `calendar.py`, not `{NAMES[0]}`.\n"
        ctx = build_context(self.files(), "x", issue)
        self.assertEqual(ctx.file_paths()[0], "app/calendar.py")
        self.assertEqual(ctx.by_title, set())

    def test_vibe_stays_with_what_is_named(self):
        ctx = build_context(self.files(), "x", ISSUE, level="vibe")
        self.assertEqual(ctx.by_title, set())
        self.assertNotIn("app/calendar.py", ctx.file_paths())
        self.assertIn("app/calendar.py",
                      build_context(self.files(), "x", ISSUE, level="lite").file_paths())

    def test_nearest_leaves_out_tests_and_keeps_the_limit(self):
        files = self.files({**SOURCES, "app/export.py": "def export_all():\n    return 1\n",
                            "app/event.py": "def drops():\n    return 1\n"})
        found = nearest(files, TITLE, 2)
        self.assertEqual(len(found), 2)
        self.assertEqual(next(iter(found)), "app/calendar.py")
        self.assertEqual(found["app/calendar.py"], ["export_calendar"])
        self.assertNotIn("tests/test_calendar.py", nearest(files, TITLE, 20))

    def compare(self, sources, languages=()):
        """The words must weigh what they do in an atom index."""
        text = " ".join(sources.values())
        with tempfile.TemporaryDirectory() as root:
            repo, db = os.path.join(root, "repo"), os.path.join(root, "a.db")
            for name, content in sources.items():
                path = os.path.join(repo, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(content)
            for args in (["init", "-q"], ["add", "-A"],
                         ["-c", "user.name=t", "-c", "user.email=t@example.com",
                          "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
                subprocess.run(["git", "-C", repo, *args], check=True)
            build_snapshot(repo, db, languages=languages)
            words = Words(parse_repo(repo, languages=languages), text)
            with Snapshot(db) as snapshot:
                self.assertEqual(words.word_stats(), snapshot.word_stats())
                self.assertGreater(words.word_stats()[0], 0)
                for word in set(tokenize(text)):
                    got, expected = (sorted(
                        (index.places([number])[number][:2], weight, length)
                        for number, weight, length in index.word_entries(word))
                        for index in (words, snapshot))
                    self.assertEqual(got, expected, word)

    def test_words_weigh_as_in_an_index(self):
        self.compare({
            "app/shop.py": '@register(kind="basket")\nclass Basket(Container):\n'
                           '    """Holds goods.\n\n    Until paid."""\n    limit = 5\n\n'
                           '    async def add_item(self, item: Item = None) -> bool:\n'
                           '        """Put one in."""\n'
                           '        def helper():\n            return item\n'
                           '        return helper()\n\n\ntop_level_call()\n',
            "app/twice.py": "if x:\n    def f():\n        return 1\n"
                            "else:\n    def f(y):\n        return 2\n",
            "tests/test_shop.py": "def test_basket():\n    assert 1\n"})

    @unittest.skipUnless(TREE_SITTER, "needs requirements-treesitter.txt")
    def test_words_of_other_languages_weigh_the_same(self):
        self.compare({
            "web/cart.js": "class Cart { total(items) { return sum(items); } }\n"
                           "function sum(list) { return list.length; }\nstart(sum);\n",
            "db/schema.sql": "CREATE TABLE orders (id INT, buyer TEXT);\n"
                             "SELECT buyer FROM orders;\n"}, ["javascript", "sql"])

    def test_nothing_to_look_in(self):
        for sources in ({}, {"a/notes.md": f"# {TITLE}\n"}, {"a/b.py": "def broken(:\n"}):
            self.assertEqual(nearest(self.files(sources), TITLE, 3), {})
        self.assertEqual(nearest(self.files(), "zzz qqq", 3), {})


if __name__ == "__main__":
    unittest.main()
