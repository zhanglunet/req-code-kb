"""Prepare and judge the runs of the end-to-end comparison.

    python3 tools/e2e_run.py prepare --work DIR   # one directory per run
    python3 tools/e2e_run.py judge --work DIR     # run the fix's tests on each

`prepare` gives every run its own copy of the source before the fix, with
an environment, the requirement and, for half of them, the page that
`reqkb build` makes of it. The copy has a fresh git history, so the fix
cannot be read from it. Which run belongs to which case and group is in
DIR/private/runs.json; the directory names do not tell.

An agent is then told to do what DIR/<run>/task.md says. Move DIR/private and
the cache out of its reach first: they hold the fixes. `judge` copies the
fix's test files over the result and calls a run solved when every
`fail_to_pass` test passes and no test that passed both before and after
the real fix fails. Run ids starting with `null` (nothing changed) and
`gold` (the real fix) check the judge itself.

Run `e2e_cases.py check` first, with the same --cache. The second round uses
--cases tools/e2e_cases_hard.json --requirements tools/e2e_requirements_hard.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_cases import CASES_PATH, TEST, clone, git, install, outcomes, test_targets  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = Path(__file__).with_name("e2e_requirements")
GROUPS = ("control", "page")
TASK = """Implement a fix in a Python repository.

- Repository: {home}/repo
- Requirement: {home}/requirement.md (read it first)
{page}- Python environment, already installed: {home}/repo/.venv/bin/python

Change the source code so that the requirement is met, and add or update tests as you see fit. \
Do not break existing behaviour. Run the relevant tests with the environment above.

Rules: stay inside {home}; do not read any other directory on this machine except installed \
packages in the environment. Do not use the web, GitHub, git remotes or package downloads. \
Do not start other agents. Do not commit. Do not ask questions; decide yourself.

When done, answer with one sentence saying what you changed.
"""
PAGE_LINE = ("- Knowledge page: {home}/knowledge.md (read it second; it lists code that is probably "
             "related to the requirement, and may be incomplete)\n")
VERSION = {"SETUPTOOLS_SCM_PRETEND_VERSION": "9999.0"}


def environment(repo: Path) -> dict[str, str]:
    env = {**os.environ, "VIRTUAL_ENV": str(repo / ".venv"), **VERSION}
    for name in ("PYTHONPATH", "PYTEST_ADDOPTS"):
        env.pop(name, None)
    return env


def export(source: Path, commit: str, dest: Path) -> None:
    if dest.exists():  # left by an earlier attempt that did not finish
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    archive = subprocess.Popen(["git", "-C", str(source), "archive", commit],
                               stdout=subprocess.PIPE)
    subprocess.run(["tar", "-xf", "-", "-C", str(dest)], stdin=archive.stdout, check=True)
    if archive.wait():
        raise SystemExit(f"git archive {commit} failed")


def page(case: dict, work: Path, cache: Path, requirements: Path) -> Path:
    """The knowledge page of a case, built from the source before the fix."""
    private = work / "private"
    kb = private / "kb" / str(case["issue"])
    result = kb / "requirements" / f"{case['issue']}.md"
    if not result.exists():
        source = private / "source" / str(case["issue"])
        export(clone(case["repo"], cache), case["base"], source)
        subprocess.run([sys.executable, "-W", "ignore", "-m", "reqkb", "build", "--repo", str(source),
                        "--req", str(requirements / f"{case['issue']}.md"),
                        "--kb", str(kb), "--yes"], cwd=ROOT, check=True, capture_output=True)
    return result


def prepare_run(run: dict, case: dict, work: Path, cache: Path, requirements: Path) -> None:
    home = work / run["run"]
    repo = home / "repo"
    if (home / "ready").exists():
        return
    export(clone(case["repo"], cache), case["base"], repo)
    requirement = (requirements / f"{case['issue']}.md").read_text(encoding="utf-8")
    (home / "requirement.md").write_text(requirement, encoding="utf-8")
    if run["group"] == "page":
        (home / "knowledge.md").write_bytes(page(case, work, cache, requirements).read_bytes())
    extra = PAGE_LINE.format(home=home) if run["group"] == "page" else ""
    (home / "task.md").write_text(TASK.format(home=home, page=extra), encoding="utf-8")
    install(repo, case["repo"], environment(repo))
    with open(repo / ".gitignore", "a", encoding="utf-8") as ignore:
        ignore.write("\n/.venv/\n*.egg-info/\n")
    for command in (["init", "-q"], ["add", "-A"],
                    ["-c", "user.name=base", "-c", "user.email=base@example.invalid",
                     "commit", "-q", "-m", "base"]):
        git(repo, *command)
    if case["repo"] == "sympy/sympy":  # it takes its version from the last tag
        tag = git(clone(case["repo"], cache), "describe", "--tags", "--abbrev=0",
                  "--match", "sympy-*", case["base"]).strip()
        git(repo, "tag", tag)
    # Black keeps its parser tables in the user's cache directory, one set per version. All
    # runs have the same version, so without this one run would read the tables of another.
    site = next((repo / ".venv" / "lib").glob("python*/site-packages"))
    (site / "e2e_cache.pth").write_text(
        f"import os; os.environ.setdefault('BLACK_CACHE_DIR', {str(home / 'cache')!r})\n",
        encoding="utf-8")
    (home / "ready").touch()


def prepare(cases: list[dict], work: Path, cache: Path, requirements: Path,
            groups: tuple[str, ...], repeats: int, jobs: int) -> None:
    listing = work / "private" / "runs.json"
    listing.parent.mkdir(parents=True, exist_ok=True)
    if listing.exists():
        runs = json.loads(listing.read_text(encoding="utf-8"))
    else:
        plan = [(c["issue"], group, n) for n in range(1, repeats + 1)
                for c in cases for group in groups]
        random.Random(20261225).shuffle(plan)
        runs = [{"run": f"r{i:02}", "issue": issue, "group": group, "repeat": n}
                for i, (issue, group, n) in enumerate(plan, 1)]
        # Pilot runs do not count towards the result.
        runs += [{"run": f"p{i}", "issue": issue, "group": group, "repeat": 0}
                 for i, (issue, group) in enumerate(
                     ((c["issue"], g) for c in (cases[0], cases[-1]) for g in groups), 1)]
        runs += [{"run": f"{kind}-{c['issue']}", "issue": c["issue"], "group": kind, "repeat": 0}
                 for c in cases for kind in ("null", "gold")]
        listing.write_text(json.dumps(runs, indent=1) + "\n", encoding="utf-8")
    by_issue = {c["issue"]: c for c in cases}
    for case in cases:
        clone(case["repo"], cache)
        if "page" in groups:
            page(case, work, cache, requirements)
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(lambda r: prepare_run(r, by_issue[r["issue"]], work, cache,
                                             requirements), runs))


def restore(repo: Path, patch: Path) -> None:
    """Put back the change a run made, without what judging it did to the tests."""
    git(repo, "reset", "-q", "--hard", "HEAD")
    git(repo, "clean", "-fdq")
    if patch.stat().st_size:
        git(repo, "apply", "--index", "--whitespace=nowarn", str(patch))


def judge_run(run: dict, case: dict, work: Path, cache: Path) -> dict:
    repo, source = work / run["run"] / "repo", clone(case["repo"], cache)
    base, fix = case["base"], case["fix"]
    saved = work / "private" / f"{run['run']}.patch"
    if saved.exists():
        restore(repo, saved)
    elif run["group"] == "gold":
        patch = git(source, "diff", "--binary", base, fix)
        subprocess.run(["git", "-C", str(repo), "apply", "--whitespace=nowarn"],
                       input=patch, text=True, check=True)
    git(repo, "add", "-A")
    changed = git(repo, "diff", "--cached", "--name-only", "HEAD").split()
    if not saved.exists():
        saved.write_text(git(repo, "diff", "--cached", "--binary", "HEAD"), encoding="utf-8")
    # The fix's tests replace whatever the run did to existing test files.
    tracked = [p for p in git(repo, "ls-tree", "-r", "--name-only", "HEAD").split("\n")
               if TEST.search(p) and p in changed]
    if tracked:
        git(repo, "checkout", "-q", "HEAD", "--", *tracked)
    for line in git(source, "diff", "--name-status", "--no-renames", base, fix).splitlines():
        state, path = line.split("\t")
        if not TEST.search(path):
            continue
        target = repo / path
        if state == "D":
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.run(["git", "-C", str(source), "show", f"{fix}:{path}"],
                                          check=True, capture_output=True).stdout)
    report = work / "private" / f"{run['run']}.xml"
    report.unlink(missing_ok=True)
    timed_out = False
    try:
        subprocess.run([str(repo / ".venv/bin/python"), "-m", "pytest", "-q",
                        *(["-n", "2"] if case["repo"] == "pydata/xarray" else []),
                        "-p", "no:cacheprovider", f"--junitxml={report}", *test_targets(case)],
                       cwd=repo, env=environment(repo), capture_output=True, timeout=900)
    except subprocess.TimeoutExpired:  # a change that hangs the tests did not solve the case
        timed_out = True
    result = outcomes(report) if report.exists() else {}
    tree = cache / "trees" / f"{case['repo'].split('/')[1]}-{case['issue']}" / ".venv"
    before, after = outcomes(tree / "before.xml"), outcomes(tree / "after.xml")
    kept = [t for t, s in after.items() if s == "passed" and before.get(t) == "passed"]
    failed = [t for t in case["fail_to_pass"] if result.get(t) != "passed"]
    broken = [t for t in kept if result.get(t) != "passed"]
    return {**run, "solved": not (failed or broken or timed_out), "failed": failed, "broken": broken,
            "changed": changed, "timed_out": timed_out,
            "right_file": bool(set(changed) & set(case["source"]))}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["prepare", "judge"])
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "reqkb-e2e")
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--requirements", type=Path, default=REQUIREMENTS)
    parser.add_argument("--group", action="append", choices=GROUPS,
                        help="prepare only these groups")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--run", action="append", default=[], help="judge only these")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    work, cache = args.work.resolve(), args.cache.resolve()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    if args.action == "prepare":
        prepare(cases, work, cache, args.requirements.resolve(), tuple(args.group or GROUPS),
                args.repeats, args.jobs)
        return 0
    by_issue = {c["issue"]: c for c in cases}
    runs = json.loads((work / "private/runs.json").read_text(encoding="utf-8"))
    runs = [r for r in runs if not args.run or r["run"] in args.run]
    with ThreadPoolExecutor(args.jobs) as pool:
        for r in pool.map(lambda r: judge_run(r, by_issue[r["issue"]], work, cache), runs):
            (work / "private" / f"{r['run']}.json").write_text(
                json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            print(r["run"], r["issue"], r["group"], "修好" if r["solved"] else "没修好",
                  f"判定测试没通过 {len(r['failed'])}，弄坏 {len(r['broken'])}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
