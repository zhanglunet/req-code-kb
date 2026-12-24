"""Does ``reqkb find`` rank the right definition among the first few?

Two sets, neither written with the results in view:

    issues      titles of the issues in blind_cases.json; right is any
                definition that the merged fix changed
    questions   find_questions.json: what a user of click may want to
                do; right is any of the definitions listed there, and
                `evidence` for it should name one of the test files

    python3 tools/find_bench.py               # issues (development set)
    python3 tools/find_bench.py --questions
    python3 tools/find_bench.py --holdout     # do not tune against it

The baseline ranks the same definitions by the words of their code
alone. A result counts when it shows the definition or its top-level
class. Sources, issue texts and patches are kept in --cache, as for
blind_bench.py; the patches come from the same pinned dataset.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from blind_bench import CASES_PATH, ROWS_URL, checkout, load_issues  # noqa: E402

from reqkb.atoms import FORMAT_VERSION, Snapshot, build_snapshot  # noqa: E402
from reqkb.capabilities import MAX_LIMIT, search  # noqa: E402
from reqkb.evidence import gather  # noqa: E402
from reqkb.retrieve import tokenize  # noqa: E402

QUESTIONS_PATH = Path(__file__).with_name("find_questions.json")
TOPS = (1, 3, 5, 10)


def load_patches(cases: list[dict], cache: Path) -> dict[str, str]:
    path = cache / "patches.json"
    patches = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    offset = 0
    while any(case["id"] not in patches for case in cases):
        with urllib.request.urlopen(ROWS_URL.format(offset=offset), timeout=60) as resp:
            rows = json.load(resp)["rows"]
        if not rows:
            raise SystemExit("the dataset no longer holds every case")
        patches.update((r["row"]["instance_id"], r["row"]["patch"]) for r in rows)
        offset += len(rows)
    path.write_text(json.dumps(patches), encoding="utf-8")
    return patches


def changed_lines(patch: str) -> list[tuple[str, int]]:
    """(path, line before the fix) of each removal and insertion."""
    found, path, line = [], None, 0
    for text in patch.splitlines():
        if text.startswith("--- "):
            path = text[6:] if text.startswith("--- a/") else None
        elif text.startswith("+++ "):
            continue
        elif match := re.match(r"@@ -(\d+)", text):
            line = int(match[1])
        elif text.startswith("-"):
            found.append((path, line))
            line += 1
        elif text.startswith("+"):
            found.append((path, max(line - 1, 1)))
        elif text.startswith(" "):
            line += 1
    return [(path, line) for path, line in found if path]


def snapshot_of(case: dict, cache: Path) -> Path:
    path = cache / "atoms" / f"{case['id']}.v{FORMAT_VERSION}.db"
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        part = path.with_suffix(f".{os.getpid()}.part")
        build_snapshot(checkout(case, cache), part, repo_name=case["id"])
        os.replace(part, path)
    return path


def top_level(atom: dict) -> tuple[str, str]:
    return atom["path"], atom["qualname"].partition(".")[0]


def rank_of(answers: set, order: list) -> int | None:
    return next((rank for rank, key in enumerate(order, 1) if key in answers), None)


def by_code(snapshot: Snapshot, question: str) -> list[tuple[str, str]]:
    """Baseline: TF-IDF of the code of each definition."""
    counts, df = [], Counter()
    lines: dict[str, list[list[str]]] = {}
    for atom in snapshot.searchable():
        path = atom["path"]
        if path not in lines:
            lines[path] = [tokenize(line) for line in snapshot.lines(path)]
        words = Counter(word for line in lines[path][atom["start_line"] - 1:atom["end_line"]]
                        for word in line)
        counts.append((atom, words))
        df.update(words.keys())
    wanted = set(tokenize(question))
    best: dict[tuple[str, str], float] = {}
    for atom, words in counts:
        weights = {w: n * (math.log((1 + len(counts)) / (1 + df[w])) + 1) for w, n in words.items()}
        norm = math.sqrt(sum(v * v for v in weights.values())) or 1
        score = sum(weights.get(w, 0) for w in wanted) / norm
        if score > best.get(top_level(atom), 0):
            best[top_level(atom)] = score
    return sorted(best, key=lambda key: (-best[key], key))


def run_issue(job: tuple[dict, str, str, str, bool]) -> dict | None:
    case, title, patch, cache, baseline = job
    with Snapshot(snapshot_of(case, Path(cache))) as snapshot:
        answers = set()
        for path, line in changed_lines(patch):
            inside = [a for a in snapshot.in_file(path) if a["kind"] == "implementation"
                      and a["type"] in ("function", "method", "class")
                      and a["start_line"] <= line <= a["end_line"]]
            answers |= {top_level(a) for a in inside}
        if not answers:
            return None  # the fix only added definitions or changed module code
        return report(snapshot, case["id"], title, answers, baseline)


def report(snapshot: Snapshot, label: str, question: str, answers: set, baseline: bool) -> dict:
    order = [top_level(item) for item in search(snapshot, question, limit=MAX_LIMIT)["found"]]
    result = {"id": label, "question": question, "first": order[0][1] if order else "-",
              "rank": rank_of(answers, order)}
    if baseline:
        result["baseline"] = rank_of(answers, by_code(snapshot, question)[:MAX_LIMIT])
    return result


def run_questions(cache: Path, baseline: bool) -> list[dict]:
    data = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    results = []
    with Snapshot(snapshot_of(data | {"id": "click-questions"}, cache)) as snapshot:
        for item in data["questions"]:
            atoms = [a for name in item["answers"] for a in snapshot.named(name)
                     if a["qualname"] == name and a["kind"] == "implementation"
                     and a["path"].startswith(data["within"])]
            if len({a["qualname"] for a in atoms}) != len(item["answers"]):
                raise SystemExit(f"not every answer is defined: {item}")
            result = report(snapshot, "click", item["q"], {top_level(a) for a in atoms}, baseline)
            found = search(snapshot, item["q"])["found"]
            chosen = next((f for f in found if top_level(f) in {top_level(a) for a in atoms}), None)
            if chosen:
                evidence = gather(snapshot, snapshot.atom(chosen["id"]))
                tests = {test["path"] for test in evidence["test"]}
                result["test"] = bool(tests & set(item["tests"])) or not tests and not item["tests"]
            results.append(result)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--questions", action="store_true")
    parser.add_argument("--holdout", action="store_true")
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "reqkb-blind")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    if args.questions:
        results = run_questions(args.cache, args.baseline)
    else:
        data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
        cases = data["holdout" if args.holdout else "cases"]
        issues, patches = load_issues(cases, args.cache), load_patches(cases, args.cache)
        jobs = [(case, issues[case["id"]].strip().splitlines()[0], patches[case["id"]],
                 str(args.cache), args.baseline) for case in cases]
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            results = [r for r in pool.map(run_issue, jobs) if r]
    for r in results:
        print(f"{r['id']}: 第 {r['rank'] or '-'} 名"
              + (f"（对照 {r['baseline'] or '-'}）" if args.baseline else "")
              + ("" if "test" not in r else "，测试" + ("对" if r["test"] else "没找到"))
              + f"  {r['question'][:80]} → {r['first']}")
    for name, label in (("rank", "reqkb find"), ("baseline", "对照：只看代码的 TF-IDF")):
        if name in results[0]:
            print(f"{label}：{len(results)} 个问题，" + "，".join(
                f"前 {top} 名 {sum(1 for r in results if r[name] and r[name] <= top)}"
                for top in TOPS))
    if args.questions:
        print(f"前 5 名找对的 {sum('test' in r for r in results)} 个里，"
              f"{sum(r.get('test', False) for r in results)} 个取到了对应的测试")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
