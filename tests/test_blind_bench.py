"""Offline checks of the blind benchmark: its metrics and its case list.

    python3 tests/test_blind_bench.py
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from blind_bench import CASES_PATH, SETS, score, summarize, tfidf_baselines  # noqa: E402
from reqkb.parse import FileInfo  # noqa: E402


class BlindBenchTest(unittest.TestCase):
    def test_score(self):
        got = score(["x.py", "a.py", "t.py", "y.py"], ["a.py", "b.py"], ["t.py"])
        self.assertEqual(got, {"recall": 0.5, "precision": 0.5,
                               "first_hit": 2, "missed": ["b.py"]})

    def test_a_test_file_alone_is_not_a_source_hit(self):
        got = score(["t.py"], ["a.py"], ["t.py"])
        self.assertEqual((got["recall"], got["precision"], got["first_hit"]),
                         (0.0, 1.0, None))
        self.assertEqual(score([], ["a.py"], [])["precision"], 0.0)

    def test_summary(self):
        s = summarize([score(["a.py"], ["a.py"], []),
                       score(["1", "2", "3", "a.py"], ["a.py"], []),
                       score(["x.py"], ["a.py"], [])])
        self.assertEqual((s["cases"], s["hit_any"], s["hit_top3"]), (3, 2, 1))
        self.assertAlmostEqual(s["recall"], 2 / 3)
        self.assertAlmostEqual(s["precision"], 1.25 / 3)

    def test_baseline_obeys_the_budget(self):
        files = {f"f{i}.py": FileInfo(f"f{i}.py", "needle filler\n" * 1000)
                 for i in range(12)}
        got = tfidf_baselines(files, "needle")
        self.assertEqual(len(got["top"]), 10)
        self.assertEqual(got["budget"], got["top"][:6])  # 6 x 1200 <= 8000

    def test_case_list(self):
        data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data["cases"]), 20)
        cases = [case for name in SETS if name != "click" for case in data[name]]
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        for case in cases:
            self.assertRegex(case["base"], re.compile(r"^[0-9a-f]{40}$"))
            self.assertRegex(case["issue_sha256"], re.compile(r"^[0-9a-f]{64}$"))
            self.assertTrue(case["source"], case["id"])


if __name__ == "__main__":
    unittest.main()
