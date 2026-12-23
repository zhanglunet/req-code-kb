"""Seed symbols help ranking but cannot outvote what the text is about.

    python3 tests/test_seed_cap.py
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.parse import parse_file  # noqa: E402
from reqkb.retrieve import TfIdfIndex, extract_seed_identifiers, score_files  # noqa: E402


def score(sources, req):
    with tempfile.TemporaryDirectory() as root:
        files = {}
        for name, text in sources.items():
            path = os.path.join(root, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            files[name] = parse_file(name, path)
    return score_files(files, TfIdfIndex(files), req, extract_seed_identifiers(req))


class SeedCapTest(unittest.TestCase):
    def test_many_incidental_seeds_do_not_bury_the_subject(self):
        names = [f"helper{chr(97 + i)}" for i in range(20)]
        req = ("Geometry point distance is wrong for a scaled point.\n"
               + " ".join(f"`{n}`" for n in names) + "\n")
        scores = score({
            "point.py": "# geometry point distance scaled point\n" * 5
                        + "def helpera():\n    pass\ndef helperb():\n    pass\n",
            "grab_bag.py": "\n".join(f"def {n}():\n    zebra = 1" for n in names),
        }, req)
        gap = scores["grab_bag.py"] - scores["point.py"]
        self.assertLess(gap, 10.0)  # uncapped, 18 extra definitions add 90

    def test_a_defining_file_still_beats_a_bystander(self):
        scores = score({
            "a.py": "def target_entry():\n    return 1\n",
            "b.py": "def other():\n    return 1\n",
        }, "Change `target_entry`.\n")
        self.assertGreater(scores["a.py"], scores["b.py"])


if __name__ == "__main__":
    unittest.main()
