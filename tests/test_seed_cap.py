"""Pasted code adds hints, but only names the author singled out add up.

    python3 tests/test_seed_cap.py
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.parse import parse_file  # noqa: E402
from reqkb.retrieve import (  # noqa: E402
    TfIdfIndex, _inline_seeds, extract_seed_identifiers, score_files)

NAMES = ["load_state", "save_state", "pick_plan", "run_plan",
         "undo_plan", "list_plans", "find_plan", "merge_plans"]


def define(names):
    return "".join(f"def {name}():\n    return 1\n" for name in names)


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
    sources = {"many.py": define(NAMES), "few.py": define(NAMES[:3])}

    def gap(self, req):
        scores = score(self.sources, req)
        return scores["many.py"] - scores["few.py"]

    def test_names_in_pasted_code_do_not_pile_up(self):
        block = "\n".join(f"{name}()" for name in NAMES)
        for fence in ("```", "~~~"):
            req = f"It fails.\n\n{fence}python\n# `x`\n{block}\n{fence}\n"
            self.assertLess(abs(self.gap(req)), 10.0, fence)  # uncapped: 25

    def test_names_in_the_text_add_up(self):
        req = "Explain " + ", ".join(f"`{name}`" for name in NAMES) + ".\n"
        self.assertGreater(self.gap(req), 20.0)

    def test_a_name_from_pasted_code_still_helps(self):
        scores = score({"a.py": define(["target_entry"]), "b.py": define(["other"])},
                       "It fails.\n\n```\nother_thing(target_entry)\n```\n")
        self.assertGreater(scores["a.py"], scores["b.py"] + 5.0)

    def test_inline_seeds(self):
        self.assertEqual(
            _inline_seeds("Use `alpha.beta`.\n```py\ngamma()\n```\nThen `delta`.\n"
                          "```one_line```\n~~~\n```\n`epsilon`\n~~~\n```\nopen `zeta`\n"),
            {"alpha", "beta", "delta", "one_line"})


if __name__ == "__main__":
    unittest.main()
