"""Pick and check the cases of the end-to-end comparison.

The comparison asks whether an agent changes code better with a
knowledge page than without one. A case is a fix merged after the
model's training cutoff, so the model cannot have memorised it.

    python3 tools/e2e_cases.py pick     # list the candidates, print the picks
    python3 tools/e2e_cases.py check    # run each case's tests before and after the fix

`pick` follows a fixed rule and never looks at how reqkb performs:
first-parent commits in [SINCE, UNTIL) that close an issue, change 1 to 6
Python source files and at least one Python test file. Each repository's
candidates are sorted by date and cut into equal parts; the middle one of
each part is taken. A pick that fails `check`, or whose tests pin an internal
name nobody could guess from the requirement, is replaced by hand; the
reason is noted in e2e_cases.json.

`check` keeps a case only if some test fails with the fix's tests on the
old source (`fail_to_pass`) and passes on the fixed source.

Needs git, uv and network. Clones and environments are kept in --cache.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CASES_PATH = Path(__file__).with_name("e2e_cases.json")
SINCE, UNTIL = "2026-11-01", "2026-12-25"
# repository -> number of cases; sphinx has a single candidate
REPOS = {"pydata/xarray": 3, "pylint-dev/pylint": 3, "pytest-dev/pytest": 3,
         "sphinx-doc/sphinx": 1}
INSTALL = {
    "pydata/xarray": ["-e", ".", "pytest", "pytest-asyncio", "pytest-xdist", "dask[complete]",
                      "scipy", "matplotlib", "netCDF4", "h5netcdf", "zarr",
                      "bottleneck", "numbagg", "cftime", "distributed", "hypothesis",
                      "pytest-mypy-plugins"],
    "pylint-dev/pylint": ["-e", ".", "pytest", "pytest-xdist", "pytest-benchmark",
                          "gitpython", "towncrier"],
    "pytest-dev/pytest": ["-e", ".[dev]", "pytest-xdist"],
    "sphinx-doc/sphinx": ["-e", ".", "pytest", "pytest-xdist", "defusedxml",
                          "cython", "setuptools", "typing_extensions"],
    # The second round takes its cases from more repositories.
    "sympy/sympy": ["-e", ".", "pytest", "pytest-xdist", "hypothesis", "numpy"],
    "psf/black": ["-e", ".[d,jupyter,colorama]", "pytest", "pytest-xdist"],
    "scrapy/scrapy": ["-e", ".", "pytest", "pytest-xdist", "pytest-twisted", "pyftpdlib", "pytest-timeout", "pytest-rerunfailures", "psutil",
                      "sybil", "pexpect", "attrs", "botocore", "uvloop"],
    "sqlalchemy/sqlalchemy": ["-e", ".[asyncio]", "pytest", "pytest-xdist"],
    "conan-io/conan": ["-e", ".", "-r", "conans/requirements_dev.txt",
                       "-r", "conans/requirements_server.txt"],
    "tox-dev/tox": ["-e", ".", "--group", "test", "pytest-xdist"],
    "pylint-dev/astroid": ["-e", ".", "--group", "test", "pytest-xdist"],
}
CLOSES = re.compile(r"(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?):?\s+[\w./-]*#(\d+)", re.I)
TEST = re.compile(r"(^|/)tests?(/|_)|(^|/)testing/|(^|/)test_|(^|/)conftest\.py$")
NOT_SOURCE = ("doc", "example", "asv", "script", "tools")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


def clone(name: str, cache: Path) -> Path:
    dest = cache / name.replace("/", "__")
    if not dest.exists():
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout",
                        "--shallow-since=2026-10-15",
                        f"https://github.com/{name}.git", str(dest)], check=True)
    return dest


def candidates(name: str, repo: Path) -> list[dict]:
    log = git(repo, "log", "--first-parent", "-m", "--no-renames", "--name-only",
              f"--since={SINCE}T00:00:00Z", f"--until={UNTIL}T00:00:00Z",
              "--format=%x01%H%x02%P%x02%cI%x02%s%x02%B%x02")
    found = []
    for entry in log.split("\x01")[1:]:
        commit, parents, date, subject, body, files = entry.split("\x02")
        issue = CLOSES.search(body)
        python = [p for p in files.split() if p.endswith(".py")]
        tests = [p for p in python if TEST.search(p)]
        source = [p for p in python if p not in tests and not p.startswith(NOT_SOURCE)]
        if issue and tests and 1 <= len(source) <= 6:
            found.append({"repo": name, "issue": int(issue[1]), "fix": commit,
                          "base": parents.split()[0], "date": date, "title": subject,
                          "source": source, "tests": tests})
    return sorted(found, key=lambda c: (c["date"], c["fix"]))


def pick(items: list[dict], count: int) -> list[int]:
    """The middle position of each of `count` equal parts."""
    n = len(items)
    return [(i * n // count + (i + 1) * n // count - 1) // 2 for i in range(count)]


def outcomes(report: Path) -> dict[str, str]:
    result = {}
    for case in ET.parse(report).iter("testcase"):
        kinds = {child.tag for child in case}
        state = ("failed" if kinds & {"failure", "error"}
                 else "skipped" if "skipped" in kinds else "passed")
        result[f"{case.get('classname')}::{case.get('name')}"] = state
    return result


def test_targets(case: dict) -> list[str]:
    """The test files to run. Some are not named test_*: pytest keeps one
    module per subject, pylint runs its functional tests from one file."""
    targets = [p for p in case["tests"]
               if Path(p).name.startswith("test_") or p.startswith("testing/python/")]
    if any(p.startswith("tests/functional/") for p in case["tests"]):
        targets.append("tests/test_functional.py")
    if any(p.startswith("tests/data/cases/") for p in case["tests"]):  # black
        targets.append("tests/test_format.py")
    return targets


def install(tree: Path, name: str, env: dict[str, str]) -> None:
    """Make the environment, or make it again if the last attempt stopped halfway."""
    ready = tree / ".venv" / "ready"
    if ready.exists():
        return
    subprocess.run(["uv", "venv", "-q", "--clear", "--python", "3.13", str(tree / ".venv")],
                   check=True, env=env)
    subprocess.run(["uv", "pip", "install", "-q", *INSTALL[name]], check=True, cwd=tree, env=env)
    ready.touch()


def check(case: dict, cache: Path) -> dict:
    repo = clone(case["repo"], cache)
    tree = cache / "trees" / f"{case['repo'].split('/')[1]}-{case['issue']}"
    if not tree.exists():
        git(repo, "worktree", "add", "-q", "--detach", str(tree), case["base"])
    env = {**os.environ, "VIRTUAL_ENV": str(tree / ".venv"),
           "SETUPTOOLS_SCM_PRETEND_VERSION": case.get("version", "9999.0")}
    for name in ("PYTHONPATH", "PYTEST_ADDOPTS"):
        env.pop(name, None)
    install(tree, case["repo"], env)
    changed = git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM",
                  case["base"], case["fix"]).split()
    removed = git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=D",
                  case["base"], case["fix"]).split()
    # Test data counts as tests too; everything else belongs to the fix.
    test_files = [p for p in changed if TEST.search(p)]
    runs = {}
    for state in ("before", "after"):
        git(tree, "checkout", "-q", "--force", case["base"])
        git(tree, "clean", "-fdq", "-e", ".venv", "-e", "*.egg-info")
        files = test_files if state == "before" else changed
        git(tree, "checkout", "-q", case["fix"], "--", *files)
        gone = [p for p in removed if state == "after" or TEST.search(p)]
        for path in gone:
            (tree / path).unlink(missing_ok=True)
        report = tree / ".venv" / f"{state}.xml"
        report.unlink(missing_ok=True)
        targets = [p for p in test_targets(case) if (tree / p).exists()]
        done = subprocess.run(
            [str(tree / ".venv/bin/python"), "-m", "pytest", "-q",
             # In a worker, a crashing interpreter is one failed test, not a lost run.
             *(["-n", "2"] if case["repo"] == "pydata/xarray" else []),
             "-p", "no:cacheprovider", f"--junitxml={report}", *targets],
            cwd=tree, env=env, capture_output=True, text=True, timeout=900)
        if not report.exists():
            return {**case, "error": (done.stdout + done.stderr)[-600:]}
        runs[state] = outcomes(report)
    return {**case, **compare(runs["before"], runs["after"])}


def compare(before: dict[str, str], after: dict[str, str]) -> dict:
    """What the fix changed. A test that was skipped or never collected
    before the fix did not show the bug, so it is not `fail_to_pass`."""
    passed = {t for t, s in after.items() if s == "passed"}
    return {"fail_to_pass": sorted(t for t in passed if before.get(t) == "failed"),
            "pass_to_pass": sum(before.get(t) == "passed" for t in passed),
            "still_failing": sorted(t for t, s in after.items() if s == "failed")}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["pick", "check"])
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "reqkb-e2e")
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--issue", type=int, action="append", default=[])
    parser.add_argument("--json", type=Path, help="write the result here")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    # Subprocesses run in other directories, so a relative path would move.
    args.cache = args.cache.resolve()
    args.cache.mkdir(parents=True, exist_ok=True)
    result = []
    if args.action == "pick":
        for name, count in REPOS.items():
            items = candidates(name, clone(name, args.cache))
            chosen = pick(items, count)
            for i, case in enumerate(items):
                print("*" if i in chosen else " ", name, case["date"][:10],
                      f"#{case['issue']}", case["fix"][:9], case["title"])
            result += [items[i] for i in chosen]
    else:
        cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
        cases = [c for c in cases if not args.issue or c["issue"] in args.issue]
        # Cases share a clone per repository, so make the clones before the workers start.
        for name in sorted({c["repo"] for c in cases}):
            clone(name, args.cache)
        with ThreadPoolExecutor(args.jobs) as pool:
            for case in pool.map(lambda c: check(c, args.cache), cases):
                result.append(case)
                print(case["repo"], f"#{case['issue']}", case.get("error") or
                      f"由失败变通过 {len(case['fail_to_pass'])}，一直通过 "
                      f"{case['pass_to_pass']}，修复后仍失败 {len(case['still_failing'])}",
                      flush=True)
    if args.json:
        args.json.write_text(json.dumps({"cases": result}, ensure_ascii=False, indent=1)
                             + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
