"""Cases are put into the right layer: how many calls lie between what a
requirement names and the file of the fix (tools/layers.py).

    python3 tests/test_layers.py
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import blind_bench  # noqa: E402
from layers import distances, label, layer, nearest_layer, way  # noqa: E402

from reqkb.parse import parse_repo  # noqa: E402

# start() > middle() > far() > last(), and one file that nothing calls.
FILES = {
    "a.py": "from b import middle\n\ndef start():\n    return middle()\n",
    "b.py": "from c import far\n\ndef middle():\n    return far()\n",
    "c.py": "from d import last\n\ndef far():\n    return last()\n",
    "d.py": "def last():\n    return 1\n",
    "alone.py": "def nobody_calls_this():\n    return 2\n",
    "settings.py": "DEBUG = True\n",
}


class Labels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in FILES.items():
                (Path(tmp) / name).write_text(text)
            cls.files = parse_repo(tmp)

    def of(self, text: str, *targets: str) -> tuple:
        found = label(self.files, text, list(targets))
        return nearest_layer(found["hops"]), found.get("why")

    def test_the_seed_is_the_target(self):
        self.assertEqual(self.of("Fix `start`", "a.py"), ("0", None))

    def test_one_and_two_calls_away(self):
        self.assertEqual(self.of("Fix `start`", "b.py"), ("1", None))
        self.assertEqual(self.of("Fix `start`", "c.py"), ("2", None))

    def test_callers_count_as_well(self):
        self.assertEqual(self.of("Fix `far`", "b.py"), ("1", None))
        self.assertEqual(self.of("Fix `far`", "a.py"), ("2", None))

    def test_further_than_the_search_walks(self):
        self.assertEqual(self.of("Fix `start`", "d.py"), ("3+", None))

    def test_no_way_there(self):
        self.assertEqual(self.of("Fix `start`", "alone.py"), ("∞", "no-path"))

    def test_no_seed(self):
        self.assertEqual(self.of("Fix start", "a.py"), ("∞", "no-seed"))
        self.assertEqual(self.of("Fix `unheard_of`", "a.py"), ("∞", "no-seed"))

    def test_a_target_that_defines_nothing(self):
        self.assertEqual(self.of("Fix `start`", "settings.py"), ("∞", "no-node"))

    def test_a_file_named_by_the_text(self):
        self.assertEqual(self.of("Change `settings`", "settings.py"), ("0", None))

    def test_the_method_init_does_not_name_a_package(self):
        self.assertEqual(label({**self.files, "p/__init__.py": self.files["settings.py"]},
                               "Fix `start` and `__init__`", ["p/__init__.py"])["hops"], {"p/__init__.py": None})

    def test_the_nearest_of_several_targets_counts(self):
        found = label(self.files, "Fix `start`", ["d.py", "b.py", "alone.py"])
        self.assertEqual(found["hops"], {"d.py": 3, "b.py": 1, "alone.py": None})
        self.assertEqual(nearest_layer(found["hops"]), "1")
        self.assertNotIn("why", found)
        self.assertEqual(found["way"]["d.py"], ["a.py:start", "b.py:middle", "c.py:far", "d.py:last"])

    def test_distances_in_a_circle(self):
        edges = {"a": "b", "b": "c", "c": "a"}
        found = distances(["a"], lambda nodes: ((n, edges[n]) for n in nodes))
        self.assertEqual({n: hops for n, (hops, _) in found.items()}, {"a": 0, "b": 1, "c": 2})
        self.assertEqual(way(found, "c"), ["a", "b", "c"])

    def test_names(self):
        self.assertEqual([layer(n) for n in (0, 1, 2, 3, 9, None)], ["0", "1", "2", "3+", "3+", "∞"])


def case(id_: str, at: str, hit: int | None, tokens: int = 100) -> dict:
    return {"id": id_, "layer": at, "first_hit": hit, "recall": float(hit is not None),
            "precision": 0.1, "tokens": tokens, "missed": [] if hit else ["x.py"],
            "hops": {"x.py": None if at == "∞" else int(at)}}


class Tables(unittest.TestCase):
    now = [case("a", "0", 1), case("b", "0", 4, 300), case("c", "∞", 2)]
    old = {r["id"]: r for r in (case("a", "0", 1), case("b", "0", 4, 300), case("c", "∞", None))}

    def test_each_layer_has_its_own_line(self):
        lines = blind_bench.by_layer(self.now).splitlines()
        self.assertEqual(lines[2:], ["| 0 | 2（样本少） | 2/2 | 1/2 | 100.0% | 200 |",
                                     "| ∞ | 1（样本少） | 1/1 | 1/1 | 100.0% | 100 |"])

    def test_a_comparison_tells_which_layer_moved(self):
        lines = blind_bench.by_layer(self.now, self.old).splitlines()
        self.assertNotIn("→", lines[2])
        self.assertIn("0/1 → **1/1**", lines[3])
        self.assertEqual(blind_bench.changed(self.now, self.old), "新命中 1 个：c（∞ 跳）\n不再命中 0 个")

    def test_files(self):
        self.assertTrue(blind_bench.by_file(self.now).endswith("0 跳 2/2，∞ 跳 1/1"))


class Kept(unittest.TestCase):
    def test_every_case_has_a_label(self):
        cases = json.loads(blind_bench.CASES_PATH.read_text(encoding="utf-8"))
        labels = json.loads(blind_bench.LAYERS_PATH.read_text(encoding="utf-8"))
        # The unseen set gets its labels when it is run.
        ids = [c["id"] for name in blind_bench.SETS if name != blind_bench.UNSEEN
               for c in cases[name]]
        self.assertEqual(sorted(ids), sorted(labels))
        for one in labels.values():
            self.assertEqual("why" in one, all(n is None for n in one["hops"].values()))


if __name__ == "__main__":
    unittest.main()
