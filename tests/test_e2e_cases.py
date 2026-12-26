"""The end-to-end cases: the selection rule and the stored list agree."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import e2e_cases  # noqa: E402
import e2e_run  # noqa: E402


class PickTest(unittest.TestCase):
    def test_takes_the_middle_of_each_part(self):
        self.assertEqual(e2e_cases.pick(list(range(9)), 3), [1, 4, 7])
        self.assertEqual(e2e_cases.pick(list(range(11)), 3), [1, 4, 8])
        self.assertEqual(e2e_cases.pick(["only"], 1), [0])

    def test_reads_the_closed_issue_not_a_reference(self):
        self.assertEqual(e2e_cases.CLOSES.search("Closes #12")[1], "12")
        self.assertEqual(e2e_cases.CLOSES.search("fixes: a/b#3")[1], "3")
        self.assertIsNone(e2e_cases.CLOSES.search("Refs #12"))


class RunTest(unittest.TestCase):
    def test_a_run_can_be_judged_again(self):
        with tempfile.TemporaryDirectory() as home:
            repo, patch = Path(home) / "repo", Path(home) / "run.patch"
            repo.mkdir()
            (repo / "a.py").write_text("old\n", encoding="utf-8")
            for command in (["init", "-q"], ["add", "-A"],
                            ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                             "commit", "-q", "-m", "base"]):
                e2e_cases.git(repo, *command)
            (repo / "a.py").write_text("fixed\n", encoding="utf-8")
            patch.write_text(e2e_cases.git(repo, "diff"), encoding="utf-8")
            for _ in range(2):  # judging adds the fix's tests; that must not stay
                (repo / "test_a.py").write_text("", encoding="utf-8")
                e2e_run.restore(repo, patch)
                self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "fixed\n")
                self.assertFalse((repo / "test_a.py").exists())
            patch.write_text("", encoding="utf-8")
            e2e_run.restore(repo, patch)
            self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "old\n")


class InstallTest(unittest.TestCase):
    def test_a_failed_installation_is_tried_again(self):
        with tempfile.TemporaryDirectory() as home:
            tree, calls = Path(home), []

            def run(command, **_):
                calls.append(command[1])
                (tree / ".venv").mkdir(exist_ok=True)
                if calls == ["venv", "pip"]:
                    raise OSError("network")

            with mock.patch.object(e2e_cases.subprocess, "run", run):
                with self.assertRaises(OSError):
                    e2e_cases.install(tree, "pytest-dev/pytest", {})
                for _ in range(2):  # the second call finds it ready
                    e2e_cases.install(tree, "pytest-dev/pytest", {})
            self.assertEqual(calls, ["venv", "pip", "venv", "pip"])


class CompareTest(unittest.TestCase):
    def test_only_a_real_failure_before_the_fix_counts(self):
        before = {"bug": "failed", "skip": "skipped", "same": "passed", "env": "failed"}
        after = {"bug": "passed", "skip": "passed", "uncollected": "passed",
                 "same": "passed", "env": "failed"}
        self.assertEqual(e2e_cases.compare(before, after),
                         {"fail_to_pass": ["bug"], "pass_to_pass": 1,
                          "still_failing": ["env"]})


class StoredCasesTest(unittest.TestCase):
    def test_every_case_can_be_judged(self):
        cases = json.loads(e2e_cases.CASES_PATH.read_text(encoding="utf-8"))["cases"]
        self.assertEqual(len(cases), sum(e2e_cases.REPOS.values()))
        for case in cases:
            with self.subTest(case["issue"]):
                requirement = ROOT / "tools/e2e_requirements" / f"{case['issue']}.md"
                text = requirement.read_text(encoding="utf-8")
                self.assertTrue(text.startswith("# "))
                for path in case["source"]:  # must not say where the fix goes
                    self.assertNotIn(Path(path).name, text)
                self.assertTrue(case["fail_to_pass"])
                self.assertTrue(case["pass_to_pass"])
                self.assertFalse(set(case["fail_to_pass"]) & set(case["still_failing"]))
                self.assertGreaterEqual(case["date"], e2e_cases.SINCE)

    def test_the_second_round_is_complete(self):
        cases = json.loads((ROOT / "tools/e2e_cases_hard.json").read_text(encoding="utf-8"))["cases"]
        results = json.loads((ROOT / "tools/e2e_results_hard.json").read_text(encoding="utf-8"))
        for case in cases:
            self.assertGreaterEqual(len(case["source"]), 3)
            self.assertFalse(set(case["fail_to_pass"]) & set(case.get("left_out", [])))
            text = ROOT / f"tools/e2e_requirements_hard/{case['issue']}.md"
            self.assertTrue(text.read_text(encoding="utf-8").startswith("# "))
        self.assertEqual(sorted((r["issue"], r["group"]) for r in results),
                         sorted((c["issue"], g) for c in cases for g in e2e_run.GROUPS))


if __name__ == "__main__":
    unittest.main()
