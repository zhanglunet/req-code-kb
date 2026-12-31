"""Blind benchmark: retrieval recall and precision over many repositories.

Each case is a real issue from SWE-bench Verified. The input is the
issue text exactly as its author wrote it; the source is the commit
before the fix; the answer is the list of files the merged fix
touched. Nothing is hand-written, so the requirement cannot leak the
answer or favour this tool.

    python3 tools/blind_bench.py                    # all cases
    python3 tools/blind_bench.py --repo psf/requests
    python3 tools/blind_bench.py --baseline         # compare with plain TF-IDF

Compare two versions of reqkb, layer by layer:

    REQKB_CODE=/path/to/old python3 tools/blind_bench.py --json old.json
    python3 tools/blind_bench.py --against old.json    # --from new.json: do not run again

Needs git and network on the first run (GitHub for sources and the commits
before them, Hugging Face for issue texts); both are kept in --cache. Issue texts are not
stored in this repository: tools/blind_cases.json holds only ids,
commits, file paths and a SHA-256 that each downloaded text must match.

Metrics, per case and averaged over cases:
    recall      source files of the fix that were output / all of them
    precision   output files the fix touched (source or test) / output files
    first hit   position in the output of the first source file of the fix
Files that do not exist before the fix cannot be retrieved, so they
are left out of the answer.

Scores come first by layer: how many calls lie between the identifiers the
issue names and the nearest file of the fix (layers.py). The layers are kept
in blind_layers.json, so that both sides of a comparison use the same ones;
--label works them out again.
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [os.environ.get("REQKB_CODE") or str(ROOT), str(HERE)]

from layers import FEW, LAYERS, label, layer, nearest_layer  # noqa: E402

try:
    from reqkb.history import read_history  # noqa: E402
except ImportError:  # REQKB_CODE from before history was read
    read_history = None
from reqkb.parse import parse_repo  # noqa: E402
from reqkb.retrieve import (  # noqa: E402
    LEVELS, TfIdfIndex, build_context, extract_seed_identifiers, score_files, tokenize)

CASES_PATH = HERE / "blind_cases.json"
LAYERS_PATH = HERE / "blind_layers.json"
SETS = {"cases": "开发集", "holdout": "复核集", "holdout2": "第二复核集", "holdout3": "第三复核集", "click": "手写需求（click）",
        "unseen": "没看过的一批"}
UNSEEN = "unseen"  # never part of --all: once looked at, it proves nothing
ROWS_URL = ("https://datasets-server.huggingface.co/rows?dataset="
            "princeton-nlp/SWE-bench_Verified&config=default&split=test"
            "&offset={offset}&length=100")
FULL = LEVELS["full"]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_issues(cases: list[dict], cache: Path) -> dict[str, str]:
    """Issue text per case id, downloaded once and checked by hash. The
    requirements written for this tool are in the repository."""
    written = {case["id"]: (ROOT / case["requirement"]).read_text(encoding="utf-8")
               for case in cases if "requirement" in case}
    cases = [case for case in cases if case["id"] not in written]
    if not cases:
        return written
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
    return issues | written


def checkout(case: dict, cache: Path, github: str = "https://github.com") -> Path:
    """The case's source tree at its pinned commit, with the commits before it.

    The fix is not among them: only what the pinned commit descends from is
    fetched, no branch and no tag, and the clone the cases of a repository
    share lends its objects but not its names.
    """
    dest = cache / "src" / case["id"]
    done = dest / ".git" / "reqkb-history"
    if done.exists():
        return dest
    shared = cache / "git" / f"{case['repo'].replace('/', '--')}.git"

    def git(where: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(where), *args], check=True)
    if not shared.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(shared)], check=True)
    if not dest.exists():
        subprocess.run(["git", "init", "-q", str(dest)], check=True)
    git(shared, "fetch", "-q", "--no-tags", f"{github}/{case['repo']}.git",
        f"{case['base']}:refs/cases/{case['id']}")
    (dest / ".git" / "objects" / "info" / "alternates").write_text(f"{shared.resolve() / 'objects'}\n")
    (dest / ".git" / "shallow").unlink(missing_ok=True)  # kept by an older version of this tool
    git(dest, "-c", "advice.detachedHead=false", "checkout", "-q", "--force", case["base"])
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


def explain(files: dict, issue: str, source: list[str]) -> str:
    """Why a case may have been missed: the way from the text to the nearest
    file of the fix, how special the name is that starts it, and the place of
    that file when all files are ordered by score."""
    from reqkb.retrieve import _outside_fences

    told = label(files, issue, source)
    seeds = extract_seed_identifiers(issue)
    inline = extract_seed_identifiers(_outside_fences(issue))
    out = [f"正文点名 {len(inline)} 个标识符，代码块带出 {len(set(seeds) - set(inline))} 个"]
    if "why" in told:
        out.append({"no-seed": "没有一个是仓库里的定义", "no-path": "图上无路",
                    "no-node": "要改的文件不在图里"}[told["why"]])
    else:
        target = min((p for p in source if told["hops"][p] is not None), key=lambda p: told["hops"][p])
        if steps := told["way"].get(target):
            name = steps[0].rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            same = sum(any(q.rsplit(".", 1)[-1] == name for q in info.symbols) for info in files.values())
            out += [" > ".join(steps), f"{same} 个文件定义了 {name}"]
        else:
            out.append(f"{target} 的文件名就是种子")
    out.append("2 跳以内占代码文件的 {:.0%}".format(told["within"][2]))
    scores = score_files(files, TfIdfIndex(files), issue, seeds)
    order = sorted(scores, key=lambda path: (-scores[path], path))
    out.append("按分数排第 " + "、".join(str(order.index(path) + 1) for path in source) + f" 名（共 {len(order)} 个文件）")
    return "；".join(out)


def run_case(job: tuple[dict, str, str, bool, str, bool, bool, bool]) -> dict:
    case, issue, cache, baseline, level, relabel, explained, past = job
    # Old sources are full of invalid escapes; ast.parse warns on each.
    warnings.simplefilter("ignore", SyntaxWarning)
    root = checkout(case, Path(cache))
    source = [p for p in case["source"] if (root / p).is_file()]
    tests = [p for p in case["tests"] if (root / p).is_file()]
    start = time.perf_counter()
    files = parse_repo(str(root))
    told = {"history": read_history(str(root), set(files))} if past and read_history else {}
    ctx = build_context(files, case["id"], issue, level=level, **told)
    result = {
        "id": case["id"], "repo": case["repo"], "indexed": len(files),
        "seconds": round(time.perf_counter() - start, 1),
        "output": len(ctx.files), "tokens": ctx.total_tokens,
        **score(ctx.file_paths(), source, tests),
    }
    if relabel:
        result["label"] = label(files, issue, source)
    if explained and result["first_hit"] is None:
        result["explain"] = explain(files, issue, source)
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


def by_layer(results: list[dict], old: dict[str, dict] | None = None,
             baseline: bool = False) -> str:
    """The scores of each layer as a table; with ``old``, both of them."""
    head = ["跳数", "用例", "命中", "前 3 名命中", "平均召回", "平均 tokens"]
    if baseline:
        head.append("对照命中（同样预算）")
    lines = [f"| {' | '.join(head)} |", "| --- |" + " ---: |" * (len(head) - 1)]
    for name in LAYERS:
        rows = [r for r in results if r["layer"] == name]
        if not rows:
            continue
        sides = [rows] if old is None else [[old[r["id"]] for r in rows], rows]

        def cell(tell) -> str:
            told = [tell(side) for side in sides]
            return told[0] if len(set(told)) == 1 else f"{told[0]} → **{told[1]}**"
        cells = [name, f"{len(rows)}{'（样本少）' if len(rows) < FEW else ''}",
                 cell(lambda s: f"{summarize(s)['hit_any']}/{len(s)}"),
                 cell(lambda s: f"{summarize(s)['hit_top3']}/{len(s)}"),
                 cell(lambda s: f"{summarize(s)['recall']:.1%}"),
                 cell(lambda s: f"{mean(r['tokens'] for r in s):,.0f}")]
        if baseline:
            cells.append(f"{sum(r['baseline']['budget']['first_hit'] is not None for r in rows)}/{len(rows)}")
        lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines)


def by_file(results: list[dict]) -> str:
    """Every file of the fixes at its own distance: how many were output."""
    count = {name: [0, 0] for name in LAYERS}
    for r in results:
        for path, hops in r["hops"].items():
            count[layer(hops)][0] += path not in r["missed"]
            count[layer(hops)][1] += 1
    return "要改的源码文件，按各自的跳数，找到的/全部：" + "，".join(
        f"{name} 跳 {found}/{total}" for name, (found, total) in count.items() if total)


def changed(results: list[dict], old: dict[str, dict]) -> str:
    """The cases that are hit on one side only."""
    lines = []
    for title, now in (("新命中", True), ("不再命中", False)):
        ids = [f"{r['id']}（{r['layer']} 跳）" for r in results
               if (r["first_hit"] is not None) == now
               and (old[r["id"]]["first_hit"] is not None) != now]
        lines.append(f"{title} {len(ids)} 个" + ("：" + "、".join(ids) if ids else ""))
    return "\n".join(lines)


def write_labels(labels: dict[str, dict]) -> None:
    """One line for each case, so that a diff can be read."""
    lines = ",\n".join(f" {json.dumps(i)}: {json.dumps(v)}" for i, v in sorted(labels.items()))
    LAYERS_PATH.write_text("{\n" + lines + "\n}\n", encoding="utf-8")


def format_summary(name: str, s: dict) -> str:
    return (f"{name}：{s['cases']} 个用例，平均召回 {s['recall']:.1%}，"
            f"平均精度 {s['precision']:.1%}，命中源码文件 "
            f"{s['hit_any']}/{s['cases']}，前 3 名命中 {s['hit_top3']}/{s['cases']}")


def load_old(path: Path | None, cases: list[dict], parser: argparse.ArgumentParser) -> dict | None:
    """The results to compare with, which have to cover these cases."""
    if path is None:
        return None
    old = {r["id"]: r for r in json.loads(path.read_text(encoding="utf-8"))}
    if lacking := [case["id"] for case in cases if case["id"] not in old]:
        parser.error(f"--against lacks {len(lacking)} of these cases, such as {lacking[0]}")
    return old


def report(results: list[dict], old: dict[str, dict] | None) -> None:
    baseline = all("baseline" in r for r in results)
    names = list(dict.fromkeys(r["set"] for r in results))
    groups = [(SETS[name], [r for r in results if r["set"] == name]) for name in names]
    if len(groups) > 1:
        groups.append(("全部", results))
    for title, rows in groups:
        print(f"{title}，按需求点名的标识符到要改的文件的跳数：\n\n{by_layer(rows, old, baseline)}\n")
        print(by_file(rows))
        if old:
            print(changed(rows, old))
        print()
    if any("explain" in r for r in results):
        print("没命中的用例：\n")
        for r in results:
            if "explain" in r:
                print(f"- {r['id']}（{r['layer']} 跳）漏掉 {'、'.join(r['missed'])}：{r['explain']}")
        print()
    for repo in sorted({r["repo"] for r in results}):
        print(format_summary(repo, summarize([r for r in results if r["repo"] == repo])))
    print()
    for title, rows in groups:
        print(format_summary(f"reqkb，{title}", summarize(rows)))
    if baseline:
        for name, title in (("top", "对照：TF-IDF 前 10，不限 token"),
                            ("budget", "对照：TF-IDF 前 10，同样预算")):
            print(format_summary(
                title, summarize([r["baseline"][name] for r in results])))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", action="append", default=[],
                        help="only this owner/name; repeatable")
    parser.add_argument("--cases", action="store_true",
                        help="run the development set (the default)")
    parser.add_argument("--holdout", action="store_true",
                        help="run the second set, kept for checking a finished "
                             "change; do not tune against it")
    parser.add_argument("--holdout2", action="store_true",
                        help="run the third set, first used for title matches")
    parser.add_argument("--holdout3", action="store_true",
                        help="run the fourth set, first used for matches in history")
    parser.add_argument("--click", action="store_true",
                        help="run the three requirements written for click")
    parser.add_argument("--unseen", action="store_true",
                        help="run the set nobody has looked at; once, for a finished change")
    parser.add_argument("--all", action="store_true", help="run every set but the unseen one")
    parser.add_argument("--level", choices=LEVELS, default="full")
    parser.add_argument("--no-history", action="store_true",
                        help="leave out what earlier commits said")
    parser.add_argument("--cache", type=Path,
                        default=Path.home() / ".cache" / "reqkb-blind")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--baseline", action="store_true",
                        help="also score plain TF-IDF ranking")
    parser.add_argument("--json", type=Path, help="write per-case results here")
    parser.add_argument("--against", type=Path,
                        help="results of another version (--json) to compare with")
    parser.add_argument("--label", action="store_true",
                        help="work out the layers of these cases again and keep them")
    parser.add_argument("--explain", action="store_true",
                        help="tell more about the cases without a hit")
    parser.add_argument("--from", type=Path, dest="kept", metavar="JSON",
                        help="show these results (--json) again instead of running")
    args = parser.parse_args()

    if args.kept:
        results = json.loads(args.kept.read_text(encoding="utf-8"))
        report(results, load_old(args.against, results, parser))
        return 0
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    chosen = [name for name in SETS if getattr(args, name) or args.all and name != UNSEEN]
    cases = [{**case, "set": name} for name in chosen or ["cases"] for case in data[name]]
    if args.repo:
        cases = [case for case in cases if case["repo"] in args.repo]
    if not cases:
        parser.error("no case matches --repo")
    labels = json.loads(LAYERS_PATH.read_text(encoding="utf-8")) if LAYERS_PATH.exists() else {}
    if os.environ.get("REQKB_CODE") and (args.label or any(case["id"] not in labels for case in cases)):
        parser.error("the layers have to come from this checkout: run --label without REQKB_CODE first")
    old = load_old(args.against, cases, parser)
    args.cache.mkdir(parents=True, exist_ok=True)
    issues = load_issues(cases, args.cache)
    jobs = [(case, issues[case["id"]], str(args.cache), args.baseline, args.level,
             args.label or case["id"] not in labels, args.explain,
             not args.no_history) for case in cases]
    for case in cases:  # one after another: the cases of a repository share a clone
        checkout(case, args.cache)
    results = []
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        # The largest repositories sort last; start them first.
        futures = [pool.submit(run_case, job) for job in reversed(jobs)][::-1]
        for case, future in zip(cases, futures):
            r = future.result()
            if "label" in r:
                labels[r["id"]] = {k: v for k, v in r["label"].items() if k in ("hops", "why")}
            r["set"], r["hops"] = case["set"], labels[r["id"]]["hops"]
            r["layer"] = nearest_layer(r["hops"])
            results.append(r)
            print(f"{r['id']}: {r['layer']} 跳 召回 {r['recall']:.0%} 精度 {r['precision']:.0%} "
                  f"首个命中第 {r['first_hit'] or '-'} 名 输出 {r['output']} 个文件 "
                  f"{r['tokens']} tokens（索引 {r['indexed']} 个，{r['seconds']} 秒）"
                  + (f" 漏掉 {r['missed']}" if r["missed"] else ""), flush=True)
    if args.label:
        write_labels(labels)
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n",
                             encoding="utf-8")
    print()
    report(results, old)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
