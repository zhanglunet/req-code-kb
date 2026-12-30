"""What a requirement asks about and its context does not contain.

    python3 tests/test_coverage.py
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.coverage import MAX_UNCOVERED, features, measure, percent  # noqa: E402
from reqkb.parse import parse_repo  # noqa: E402
from reqkb.render import render_manifest, render_page  # noqa: E402
from reqkb.retrieve import TfIdfIndex, build_context  # noqa: E402

SOURCES = {
    "app/export.py": "def export_calendar(events, option):\n    return build(events)\n",
    "app/limits.py": "MAX_WIDTH = 80\n\n\ndef trim(line):\n    return line[:MAX_WIDTH]\n",
    "tests/test_limits.py": "def test_width():\n    assert MAX_WIDTH == 80 and startup\n",
    "app/other.py": "def other():\n    return 1\n",
}


class CoverageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as root:
            for name, text in SOURCES.items():
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            cls.files = parse_repo(root)
        cls.index = TfIdfIndex(cls.files)

    def measure(self, text, chosen=("app/export.py",), scores=None):
        return measure(self.files, self.index, text, chosen,
                       scores or dict.fromkeys(self.files, 0.0))

    def missing(self, text, **kwargs):
        return [gap.term for gap in self.measure(text, **kwargs).gaps]

    def context(self, text):
        ctx = build_context(self.files, "r", text, level="vibe")
        page = render_page(ctx, "https://example.com/r", "main", "r.md", [])
        meta = json.loads(render_manifest(ctx, "", {}, "now").splitlines()[0])
        return ctx, page.partition("## 未覆盖\n")[2].partition("\n## ")[0], meta

    def test_features_are_names_and_words(self):
        found = {f.term: f for f in features(self.index, (
            "Make `MAX_WIDTH` and retry_count work for the export of `export`.\n"
            "See https://example.com/ticket <!-- a hidden note -->\n"
            "```\nsome_name(value)\n```\n"))}
        self.assertEqual(set(found), {
            "MAX_WIDTH", "retry_count", "export", "make", "work", "see", "some_name", "value"})
        self.assertEqual({t for t, f in found.items() if f.named},
                         {"MAX_WIDTH", "retry_count", "export", "some_name"})
        self.assertAlmostEqual(found["export"].weight, 3 * self.index.idf["export"])
        self.assertEqual(found["work"].weight, 1.0)  # as in retrieval: unknown words count least
        self.assertGreater(found["MAX_WIDTH"].weight, found["some_name"].weight)

    def test_covered_is_what_grep_finds(self):
        # Another case, a plural, and a word of the path only.
        self.assertEqual(self.missing("`Export_Calendar` options app"), [])
        self.assertEqual(self.missing("`max_width`"), ["max_width"])
        self.assertEqual(self.missing("`max_width`", chosen=["app/limits.py"]), [])
        # "eve" is short and only part of "events".
        self.assertEqual(self.missing("eve"), ["eve"])

    def test_names_with_everyday_words_stay_whole(self):
        self.assertEqual(sorted(self.missing("export use_calendar, is_on, `to_do`")),
                         ["is_on", "to_do", "use_calendar"])

    def test_an_everyday_word_quoted_alone_is_a_name(self):
        self.assertEqual(sorted(self.missing("`all()` `Query.any` `use the export`")),
                         ["Query", "all", "any"])

    def test_a_short_name_is_no_part_of_another(self):
        # app/limits.py has MAX_WIDTH, but nothing called max.
        self.assertEqual(self.missing("`max`", chosen=["app/limits.py"]), ["max"])
        self.assertEqual(self.missing("max", chosen=["app/limits.py"]), [])

    def test_a_gap_says_where_to_look(self):
        gaps = self.measure("`MAX_WIDTH` `unheard_of`", scores={
            "app/export.py": 9.0, "tests/test_limits.py": 5.0,
            "app/limits.py": 1.0, "app/other.py": 0.0}).gaps
        self.assertEqual({g.term: (g.files, g.example) for g in gaps},
                         {"MAX_WIDTH": (2, "app/limits.py"), "unheard_of": (0, None)})

    def test_share_of_the_weight(self):
        text = "`export_calendar` `MAX_WIDTH`"
        have, lack = (f.weight for f in features(self.index, text))
        self.assertAlmostEqual(self.measure(text).share, have / (have + lack), places=4)
        self.assertEqual(self.measure(text, chosen=[]).share, 0.0)
        self.assertIsNone(self.measure("修复导出").share)
        self.assertEqual([percent(share) for share in (0.9999, 1.0, 0.29, 0.0)],
                         ["99%", "100%", "29%", "0%"])

    def test_page_and_manifest_agree(self):
        ctx, section, meta = self.context("修复 `export_calendar`，按 `MAX_WIDTH` 折行 startup。")
        self.assertEqual(ctx.file_paths(), ["app/export.py"])
        self.assertIn(f"覆盖率 {percent(meta['coverage'])}", section)
        self.assertEqual([gap["term"] for gap in meta["uncovered"]], ["MAX_WIDTH", "startup"])
        self.assertIn("- `MAX_WIDTH`：另有 2 个文件提到，先看 `app/limits.py`\n", section)
        self.assertIn("- startup：另有 1 个文件提到，先看 `tests/test_limits.py`\n", section)
        self.assertIn("中文描述不参与计算", section)
        self.assertEqual(meta["uncovered_total"], 2)

    def test_everything_covered(self):
        _, section, meta = self.context("`export_calendar`")
        self.assertIn("覆盖率 100%", section)
        self.assertEqual((meta["coverage"], meta["uncovered"], meta["uncovered_total"]),
                         (1.0, [], 0))

    def test_the_id_of_the_document_is_no_word(self):
        self.assertEqual(self.context("# r\n\n`export_calendar`")[0].coverage.total, 0)
        files = self.files
        for heading, missing in (("# req-7", []), ("# req-7 startup", ["req", "startup"])):
            ctx = build_context(files, "req-7", f"{heading}\n\n`export_calendar`", level="vibe")
            self.assertEqual([gap.term for gap in ctx.coverage.gaps][::-1], missing)

    def test_nothing_to_compare(self):
        _, section, meta = self.context("修复导出")
        self.assertIn("算不出覆盖率", section)
        self.assertIsNone(meta["coverage"])

    def test_a_long_list_is_cut_and_says_so(self):
        names = " ".join(f"`missing_{letter}`" for letter in "abcdefghijklm")
        _, section, meta = self.context(f"`export_calendar` {names}")
        self.assertEqual(len(meta["uncovered"]), MAX_UNCOVERED)
        self.assertEqual(meta["uncovered_total"], 13)
        self.assertIn("另有 3 个权重更低的没有列出", section)


if __name__ == "__main__":
    unittest.main()
