"""Blind benchmark: retrieval recall and precision over many repositories.

Each case is a real issue from SWE-bench Verified. The input is the
issue text exactly as its author wrote it; the source is the commit
before the fix; the answer is the list of files the merged fix
touched. Nothing is hand-written, so the requirement cannot leak the
answer or favour this tool.

    python3 tools/blind_bench.py                    # all cases
    python3 tools/blind_bench.py --repo psf/requests
    python3 tools/blind_bench.py --baseline         # compare with plain TF-IDF

Needs git and network on the first run (GitHub for sources, Hugging
Face for issue texts); both are kept in --cache. Issue texts are not
stored in this repository: tools/blind_cases.json holds only ids,
commits, file paths and a SHA-256 that each downloaded text must match.

Metrics, per case and averaged over cases:
    recall      source files of the fix that were output / all of them
    precision   output files the fix touched (source or test) / output files
    first hit   position in the output of the first source file of the fix
Files that do not exist before the fix cannot be retrieved, so they
are left out of the answer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
import warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reqkb.parse import parse_repo  # noqa: E402
from reqkb.retrieve import LEVELS, TfIdfIndex, build_context, tokenize  # noqa: E402

CASES_PATH = Path(__file__).with_name("blind_cases.json")
ROWS_URL = ("https://datasets-server.huggingface.co/rows?dataset="
            "princeton-nlp/SWE-bench_Verified&config=default&split=test"
            "&offset={offset}&length=100")
FULL = LEVELS["full"]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_issues(cases: list[dict], cache: Path) -> dict[str, str]:
    """Issue text per case id, downloaded once and checked by hash."""
    path = cache / "issues.json"
    issues = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    wanted = {case["id"]: case["issue_sha256"] for case in cases}
    offset = 0
    while any(case_id not in issues for case_id in wanted):
        with urllib.request.urlopen(ROWS_URL.format(offset=offset), timeout=60) as resp:
            rows = json.load(resp)["rows"]
        if not rows:
            break
        issues.update((r["row"]["instance_id"], r["row"]["problem_statement"])
                      for r in rows)
        offset += len(rows)
    for case_id, expected in wanted.items():
        if digest(issues.get(case_id, "")) != expected:
            raise SystemExit(f"{case_id}: issue text is missing or has changed upstream")
    path.write_text(json.dumps(issues, ensure_ascii=False), encoding="utf-8")
    return issues


def checkout(case: dict, cache: Path) -> Path:
    """The case's source tree at its pinned commit, fetched once."""
    dest = cache / "src" / case["id"]
    done = dest / ".git" / "reqkb-ready"
    if done.exists():
        return dest
    git = ["git", "-C", str(dest)]
    subprocess.run(["git", "init", "-q", str(dest)], check=True)
    subprocess.run([*git, "fetch", "-q", "--depth", "1",
                    f"https://github.com/{case['repo']}.git", case["base"]], check=True)
    subprocess.run([*git, "-c", "advice.detachedHead=false", "checkout", "-q",
                    "--force", "FETCH_HEAD"], check=True)
    done.touch()
    return dest


def score(output: list[str], source: list[str], tests: list[str]) -> dict:
    """Recall / precision / first-hit position of one output list."""
    hits = [p for p in output if p in source]
    touched = [p for p in output if p in source or p in tests]
    return {
        "recall": len(hits) / len(source),
        "precision": len(touched) / len(output) if output else 0.0,
        "first_hit": output.index(hits[0]) + 1 if hits else None,
        "missed": [p for p in source if p not in output],
    }


def tfidf_baselines(files: dict, issue: str) -> dict[str, list[str]]:
    """The files most similar to the issue, with no graph and no seeds.

    `top` ignores the token budget. `budget` obeys it, charging every
    file its size up to the per-file cap build_context uses.
    """
    index = TfIdfIndex(files)
    query = index.vector(tokenize(issue))
    scores = {path: index.cosine(query, path) for path in files}
    top = sorted(files, key=lambda p: (-round(scores[p], 9), p))[:FULL["max_files"]]
    budgeted, spent = [], 0
    for path in top:
        cap = FULL["per_file_tokens"] if files[path].is_code else 1500
        cost = min(files[path].token_estimate, cap)
        if spent + cost <= FULL["budget"]:
            budgeted.append(path)
            spent += cost
    return {"top": top, "budget": budgeted}


def run_case(job: tuple[dict, str, str, bool, str]) -> dict:
    case, issue, cache, baseline, level = job
    # Old sources are full of invalid escapes; ast.parse warns on each.
    warnings.simplefilter("ignore", SyntaxWarning)
    root = checkout(case, Path(cache))
    source = [p for p in case["source"] if (root / p).is_file()]
    tests = [p for p in case["tests"] if (root / p).is_file()]
    start = time.perf_counter()
    files = parse_repo(str(root))
    ctx = build_context(files, case["id"], issue, level=level)
    result = {
        "id": case["id"], "repo": case["repo"], "indexed": len(files),
        "seconds": round(time.perf_counter() - start, 1),
        "output": len(ctx.files), "tokens": ctx.total_tokens,
        **score(ctx.file_paths(), source, tests),
    }
    if baseline:
        result["baseline"] = {
            name: score(output, source, tests)
            for name, output in tfidf_baselines(files, issue).items()
        }
    return result


def summarize(results: list[dict]) -> dict:
    first = [r["first_hit"] for r in results]
    return {
        "cases": len(results),
        "recall": mean(r["recall"] for r in results),
        "precision": mean(r["precision"] for r in results),
        "hit_any": sum(f is not None for f in first),
        "hit_top3": sum(f is not None and f <= 3 for f in first),
    }


def format_summary(name: str, s: dict) -> str:
    return (f"{name}：{s['cases']} 个用例，平均召回 {s['recall']:.1%}，"
            f"平均精度 {s['precision']:.1%}，命中源码文件 "
            f"{s['hit_any']}/{s['cases']}，前 3 名命中 {s['hit_top3']}/{s['cases']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", action="append", default=[],
                        help="only this owner/name; repeatable")
    parser.add_argument("--holdout", action="store_true",
                        help="run the second set, kept for checking a finished "
                             "change; do not tune against it")
    parser.add_argument("--holdout2", action="store_true",
                        help="run the third set, first used for title matches")
    parser.add_argument("--level", choices=LEVELS, default="full")
    parser.add_argument("--cache", type=Path,
                        default=Path.home() / ".cache" / "reqkb-blind")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--baseline", action="store_true",
                        help="also score plain TF-IDF ranking")
    parser.add_argument("--json", type=Path, help="write per-case results here")
    args = parser.parse_args()

    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = data["holdout2" if args.holdout2 else "holdout" if args.holdout else "cases"]
    if args.repo:
        cases = [case for case in cases if case["repo"] in args.repo]
    if not cases:
        parser.error("no case matches --repo")
    args.cache.mkdir(parents=True, exist_ok=True)
    issues = load_issues(cases, args.cache)
    jobs = [(case, issues[case["id"]], str(args.cache), args.baseline,
             args.level) for case in cases]
    results = []
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        # The largest repositories sort last; start them first.
        futures = [pool.submit(run_case, job) for job in reversed(jobs)][::-1]
        for future in futures:
            r = future.result()
            results.append(r)
            print(f"{r['id']}: 召回 {r['recall']:.0%} 精度 {r['precision']:.0%} "
                  f"首个命中第 {r['first_hit'] or '-'} 名 输出 {r['output']} 个文件 "
                  f"{r['tokens']} tokens（索引 {r['indexed']} 个，{r['seconds']} 秒）"
                  + (f" 漏掉 {r['missed']}" if r["missed"] else ""), flush=True)
    print()
    for repo in sorted({r["repo"] for r in results}):
        print(format_summary(repo, summarize([r for r in results if r["repo"] == repo])))
    print()
    print(format_summary("reqkb", summarize(results)))
    if args.baseline:
        for name, label in (("top", "对照：TF-IDF 前 10，不限 token"),
                            ("budget", "对照：TF-IDF 前 10，同样预算")):
            print(format_summary(
                label, summarize([r["baseline"][name] for r in results])))
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n",
                             encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
