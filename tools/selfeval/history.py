"""Keep the scores of results.json as one round of improvements.

    python tools/selfeval/history.py 第四轮 --prs 90 91 --note "查出模板里读的表"

Run at the end of a round, after score.py --write. The site's page of scores
(site/evaluation.py) shows how the rounds of history.json differ. A round of
the same name is replaced.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from score import layers  # noqa: E402

KEPT = {"routes": ("found", "real", "wrong"),
        "tables": ("real", "sure", "maybe", "missed", "said seen", "said doubtful"),
        "calls": ("real", "sure", "maybe", "missed", "said seen", "said doubtful")}


def scores(results: dict) -> dict:
    """The counts of results.json that the rounds are compared by."""
    return {name: {kind: {key: found[kind].get(key, 0) for key in keys}
                   for kind, keys in KEPT.items() if kind in found}
            for name, found in results.items()}


def by_layer(results: dict) -> dict:
    """[certain, maybe, missed] tables at each distance from the handler, over
    all projects (docs/self-eval.md)."""
    return {name: [found["sure"], found["maybe"], found["missed"]]
            for name, found in layers(results, set(results)).items()}


def write(rounds: list[dict], path: Path) -> None:
    """One line for each project, so that a diff can be read."""
    blocks = []
    for one in rounds:
        head = json.dumps({k: v for k, v in one.items() if k != "scores"}, ensure_ascii=False)[1:-1]
        lines = ",\n".join(f"   {json.dumps(name)}: {json.dumps(found)}" for name, found in one["scores"].items())
        blocks.append(f' {{{head},\n  "scores": {{\n{lines}\n  }}}}')
    path.write_text("[\n" + ",\n".join(blocks) + "\n]\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("name", help="such as 第四轮")
    ap.add_argument("--note", required=True, help="what got better, in one Chinese sentence for the site")
    ap.add_argument("--prs", type=int, nargs="*", default=[])
    ap.add_argument("--date", default=date.today().isoformat())
    args = ap.parse_args()
    results = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
    path = HERE / "history.json"
    rounds = [r for r in json.loads(path.read_text(encoding="utf-8")) if r["name"] != args.name]
    rounds.append({"name": args.name, "date": args.date, "prs": args.prs, "note": args.note,
                   "layers": by_layer(results),
                   "scores": scores(results)})
    write(rounds, path)


if __name__ == "__main__":
    main()
