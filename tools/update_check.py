"""Does updating an atom index give what a full rebuild gives?

Goes through commits of a real repository, oldest first. Each one
updates the index left by the one before and is also indexed from
nothing; every table must then hold the same rows in the same order.

    python3 tools/update_check.py --repo click --last 200 --jobs 3
    python3 tools/update_check.py --repo click --revs 0.1 2.0 6.0 8.1.0
    python3 tools/update_check.py --repo click --last 40 --at-most 1

Times are only comparable with ``--jobs 1``. ``--at-most`` leaves out
commits changing more files than that, for the time of a small update.
Exits with 1 if any commit differs.
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reqkb.atoms import build_snapshot  # noqa: E402

KINDS = {"A": "added", "M": "edited", "D": "deleted", "R": "renamed", "T": "type changed"}


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True,
                          text=True, errors="replace").stdout


def changes(repo: str, old: str, new: str) -> Counter:
    status = git(repo, "diff", "--name-status", "-M", old, new).splitlines()
    return Counter(KINDS.get(line[0], line[0]) for line in status)


def differing(left: Path, right: Path) -> list[str]:
    """Tables that do not hold the same, the time of building aside."""
    with closing(sqlite3.connect(left)) as a, closing(sqlite3.connect(right)) as b:
        names = [{name for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")} for db in (a, b)]
        found = sorted(names[0] ^ names[1])
        for name in sorted(names[0] & names[1]):
            query = f"SELECT * FROM {name}" + (
                " WHERE key != 'created_at'" if name == "meta" else "")
            if a.execute(query).fetchall() != b.execute(query).fetchall():
                found.append(name)
        return found


def timed(repo: str, path: Path, commit: str, languages: list[str]) -> tuple[float, dict]:
    start = time.perf_counter()
    counts = build_snapshot(repo, str(path), commit=commit, languages=languages)
    return time.perf_counter() - start, counts


def check(job: tuple[str, list[str], list[str]]) -> list[dict]:
    """``commits[0]`` is only where the updates start from."""
    repo, commits, languages = job
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        kept = Path(tmp, "kept.sqlite")
        timed(repo, kept, commits[0], languages)
        for old, new in zip(commits, commits[1:]):
            fresh = Path(tmp, "fresh.sqlite")
            update, counts = timed(repo, kept, new, languages)
            full, all_counts = timed(repo, fresh, new, languages)
            with closing(sqlite3.connect(kept)) as db:
                links, calls, errors = (db.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
                                        for source in ("links", "calls",
                                                       "files WHERE status = 'error'"))
            rows.append({"commit": new, "changes": changes(repo, old, new), "update": update,
                         "full": full, "read": counts["read"], "all": all_counts["read"],
                         "links": links, "calls": calls, "errors": errors,
                         "differing": differing(kept, fresh)})
            fresh.unlink()
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="local clone with its history")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--last", type=int, help="this many commits of the first-parent history")
    which.add_argument("--revs", nargs="+", help="these commits, in this order")
    parser.add_argument("--until", default="HEAD", help="where --last ends")
    parser.add_argument("--at-most", type=int, help="skip commits changing more files")
    parser.add_argument("--language", action="append", default=[])
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    commits = args.revs or git(args.repo, "log", "--first-parent", "--reverse", "--format=%H",
                               f"-{args.last + 1}", args.until).split()
    pairs = [(old, new) for old, new in zip(commits, commits[1:])
             if args.at_most is None
             or 0 < changes(args.repo, old, new).total() <= args.at_most]
    if args.at_most is not None:
        jobs = [(args.repo, list(pair), args.language) for pair in pairs]
    else:
        size = -(-len(pairs) // args.jobs)
        jobs = [(args.repo, commits[start:start + size + 1], args.language)
                for start in range(0, len(pairs), size)]
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = [row for found in pool.map(check, jobs) for row in found]
    if not rows:
        raise SystemExit("no commits to check")

    bad = [row for row in rows if row["differing"]]
    for row in bad:
        print(f"DIFFERS {row['commit'][:12]}: {', '.join(row['differing'])}")
    print(f"commits {len(rows)}, differing {len(bad)}")
    print("changes: " + ", ".join(
        f"{sum(row['changes'][kind] for row in rows)} files {kind} "
        f"in {sum(kind in row['changes'] for row in rows)} commits" for kind in KINDS.values()))
    print(f"with files that could not be read whole: "
          f"{sum(row['errors'] > 0 for row in rows)} commits")
    for name in ("update", "full"):
        times = [row[name] for row in rows]
        print(f"{name}: median {statistics.median(times):.2f} s, longest {max(times):.2f} s")
    for name, text in (("read", "files read to update"), ("all", "files read in full"),
                       ("links", "links"), ("calls", "calls")):
        values = [row[name] for row in rows]
        print(f"{text}: median {statistics.median(values):g}, {min(values)} to {max(values)}")
    return bool(bad)


if __name__ == "__main__":
    raise SystemExit(main())
