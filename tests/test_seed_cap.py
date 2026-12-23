"""Pasted code adds hints, but only names the author singled out add up.

    python3 tests/test_seed_cap.py
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.parse import FileInfo, parse_file  # noqa: E402
from reqkb.retrieve import (  # noqa: E402
    TfIdfIndex, _outside_fences, extract_seed_identifiers, score_files)

NAMES = ["load_state", "save_state", "pick_plan", "run_plan",
         "undo_plan", "list_plans", "find_plan", "merge_plans"]


def inline_seeds(text):
    return set(extract_seed_identifiers(_outside_fences(text)))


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
            inline_seeds("Use `alpha.beta`.\n```py\ngamma()\n```\nThen `delta`.\n"
                          "```one_line```\n~~~\n```\n`epsilon`\n~~~\n```\nopen `zeta`\n"),
            {"alpha", "beta", "delta", "one_line"})

    def test_a_fence_closes_only_on_its_own_delimiter(self):
        text = "{0}md\n```py\n`inner`\n```\n{0} not a close\n`still`\n{0}`\nThen `after`.\n"
        self.assertEqual(inline_seeds(text.format("````")), {"after"})

    def test_fences_inside_quotes_and_lists(self):
        for text in ("> ```py\n> `a_in`\n> ```\n> `after`\n",
                     "> > ~~~\n> > `a_in`\n> > ~~~\n`after`\n",
                     ">```\n>`a_in`\n>\n>```\n`after`\n",
                     "- ```py\n  `a_in`\n  ```\n- `after`\n",
                     "1. > ```\n   > `a_in`\n   > ```\n`after`\n",
                     "> ```\n> `a_in`\n\n`after`\n",  # leaving the quote ends it
                     "```\n> ```\n`a_in`\n```\n`after`\n"):  # quoted text in a plain block
            self.assertEqual(inline_seeds(text), {"after"}, text)

    def test_quoting_pasted_code_does_not_lift_the_ceiling(self):
        block = "\n".join(["```python", *(f"{name}()" for name in NAMES), "```"])
        quoted = "\n".join("> " + line for line in block.splitlines())
        self.assertLess(abs(self.gap(f"It fails.\n\n{quoted}\n")), 10.0)

    def test_quoted_names_in_pasted_sql_do_not_pile_up(self):
        tables = [f"table_{chr(97 + i)}" for i in range(8)]
        sources = {"many.py": define(tables), "few.py": define(tables[:1]),
                   "schema.sql": "SELECT 1;\n"}
        listed = ", ".join(f"`{t}`" for t in tables)
        real = parse_file

        def parse(name, path):  # the SQL grammar is optional; its text is enough
            return FileInfo(name, sources[name]) if name.endswith(".sql") else real(name, path)

        with mock.patch(f"{__name__}.parse_file", parse):
            pasted = score(sources, f"It fails.\n\n~~~sql\nSELECT 1 FROM {listed}\n~~~\n")
            named = score(sources, f"Explain {listed}.\n")
        self.assertLess(pasted["many.py"] - pasted["few.py"], 10.0)
        self.assertGreater(named["many.py"] - named["few.py"], 20.0)


if __name__ == "__main__":
    unittest.main()
