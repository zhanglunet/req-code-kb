"""How much of what a project really does reqkb finds (docs/self-eval.md).

    python tools/selfeval/score.py                     # every project, against results.json
    python tools/selfeval/score.py mealie --examples 5 # what is missed and what is wrong
    python tools/selfeval/score.py --write             # keep the scores
    REQKB_CODE=/path/to/old python tools/selfeval/score.py   # score another version

The reference answers in truth/ come from running the projects and from the
TypeScript compiler, never from reqkb. This only reads what ``reqkb export``
writes. Exit code 1: a score got worse.
"""
from __future__ import annotations

import argparse
import collections
import functools
import gzip
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

from layers import LAYERS, distances  # noqa: E402

Count = collections.Counter


def run(*command, cwd=None, env=None, timeout=None, memory=None) -> subprocess.CompletedProcess:
    def limit():
        if memory:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (memory << 20, memory << 20))
    return subprocess.run([str(c) for c in command], cwd=cwd, env=env, timeout=timeout, text=True,
                          capture_output=True, preexec_fn=limit if memory else None)


def checkout(project: dict, cache: Path) -> tuple[Path, str]:
    """The project at its commit, as the only commit there is: who wrote
    which line is not scored, and takes minutes to find out. Gives the
    folder and the name of that commit."""
    where = cache / project["name"]

    def git(*command) -> str:
        done = run("git", *command, cwd=where, env={**os.environ, **{
            f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
            for what, value in (("NAME", "selfeval"), ("EMAIL", "selfeval@localhost"), ("DATE", "2026-01-01T00:00Z"))}})
        if done.returncode:
            raise RuntimeError(done.stderr.strip())
        return done.stdout.strip()

    if not (where / ".git").exists():
        where.mkdir(parents=True, exist_ok=True)
        git("init", "-q")
    if run("git", "cat-file", "-e", project["commit"] + "^{tree}", cwd=where).returncode:
        git("fetch", "-q", "--depth", "1", project["url"], project["commit"])
    alone = git("commit-tree", project["commit"] + "^{tree}", "-m", project["commit"])
    git("checkout", "-q", "--detach", "-f", alone)
    (where / ".git" / "shallow").unlink(missing_ok=True)
    return where, alone


def export(project: dict, where: Path, commit: str, out: Path) -> str:
    """Why there is no export, or nothing."""
    # A new index each time: the one in the project may be of other code.
    env = {**os.environ, "PYTHONPATH": os.path.abspath(os.environ.get("REQKB_CODE") or ROOT), "PYTHONHASHSEED": "0"}
    languages = [x for name in project.get("languages", ()) for x in ("--language", name)]
    with tempfile.TemporaryDirectory() as fresh:
        try:
            done = run(sys.executable, "-m", "reqkb", "export", "--repo", where, "--commit", commit,
                       "--system", project["name"], "--release", "selfeval", "--db", Path(fresh) / "atoms.sqlite",
                       "--out", out, *languages, cwd=fresh, env=env, timeout=project.get("seconds", 600), memory=8192)
        except subprocess.TimeoutExpired:
            return "timeout"
    if done.returncode:
        return "out of memory" if "MemoryError" in done.stderr else (done.stderr.strip() or "failed").splitlines()[-1][:200]
    return ""


# --- what reqkb says ----------------------------------------------------

def plain(route: str) -> str:
    """A route with its parameters unnamed: /users/{}"""
    route = re.sub(r"\\Z|\$$", "", route).replace("^", "")
    route = re.sub(r"\(\?P<\w+>[^)]*\)|<[^>]*>|\{[^}]*\}", "{}", route)
    return re.sub("//+", "/", route)


def named(table: str) -> str:
    """SQL does not tell PRODUCT from product; neither do the scores."""
    return table.lower()


class Said:
    """The export of one project."""

    def __init__(self, path: Path, where: Path) -> None:
        self.where = where
        self.rows = collections.defaultdict(list)
        with open(path, encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                self.rows[row["type"]].append(row)
        self.code = {r["id"]: r for r in self.rows["code"]}
        self.in_file = collections.defaultdict(list)
        for r in self.code.values():
            self.in_file[r["path"]].append((self.line(r), r["end"], r["id"]))
        # "<dynamic>" is a part of the path the source does not tell.
        self.routes = []
        for e in self.rows["entry"]:
            if e["kind"] == "http":
                parts = [re.escape(plain(p)) if p else "" for p in e["name"].split("<dynamic>")]
                self.routes.append((e, plain(e["name"]), re.compile("/?.*".join(parts) + r"\Z")))
        self.of_route = {}
        self.tables = collections.defaultdict(dict)
        for kind, how in (("reads", "read"), ("writes", "write"), ("mentions", "mention")):
            for r in self.rows[kind]:
                if r["from"].startswith("endpoint:"):
                    self.tables[r["from"]][how, named(r["to"].removeprefix("table:"))] = r
        self.links = {}
        for r in self.rows["calls"] + self.rows["uses"]:
            key = r["from"], r["to"]
            self.links[key] = self.links.get(key, False) or r["basis"] == "certain"
        self.next = collections.defaultdict(set)
        for kind in ("runs", "calls"):
            for r in self.rows[kind]:
                self.next[r["from"]].add(r["to"])
        self.unclear = {r.get("from") for r in self.rows["unknown"] if r["reason"] == "call"}
        self.sources = {}

    @staticmethod
    def line(row: dict) -> int:
        return int(row["at"][0].rsplit(":", 1)[1])

    def around(self, path: str, line: int) -> str:
        found = [(end - start, id_) for start, end, id_ in self.in_file[path] if start <= line <= end]
        return min(found)[1] if found else f"file:{path}"

    def entries(self, method: str, route: str) -> list[str]:
        key = method, plain(route)
        if key not in self.of_route:
            found = [(e["id"], name) for e, name, pattern in self.routes
                     if (method == "ANY" or e["method"] in ("ANY", method)) and pattern.match(key[1])]
            self.of_route[key] = [i for i, name in found if name == key[1]] or [i for i, _ in found]
        return self.of_route[key]

    def flagged(self, entries: list[str]) -> bool:
        """Whether something on the way is marked as not known."""
        todo, seen = list(entries), set()
        while todo:
            one = todo.pop()
            if one in self.unclear:
                return True
            if one not in seen:
                seen.add(one)
                todo += self.next[one]
        return False

    def decorators(self, id_: str) -> str:
        """The lines between the first decorator and the name."""
        row = self.code[id_]
        path = row["path"]
        if path not in self.sources:
            self.sources[path] = (self.where / path).read_text(encoding="utf-8", errors="replace").split("\n")
        lines, start = self.sources[path], self.line(row) - 1
        found, at = [], start
        while at < len(lines) and not re.match(r"\s*(async )?(def|class) ", lines[at]):
            found.append(lines[at])
            at += 1
        at = start - 1
        while at >= 0 and re.match(r"\s*[@)]", lines[at]):
            found.append(lines[at])
            at -= 1
        return "\n".join(found)


# --- comparing ----------------------------------------------------------

def spread(ranges: dict) -> set:
    return {(p, n) for p, rows in ranges.items() for a, b in rows for n in range(a, b + 1)}


def places(row: dict) -> list[tuple[str, int]]:
    return [(p, int(n)) for p, _, n in (a.rpartition(":") for a in row["at"])]


def compare(truth: dict, said: Said, hops: list[str] | None = None) -> tuple[dict, dict]:
    """The scores and examples; ``hops`` are the kept distances of label()."""
    score, examples = {}, collections.defaultdict(list)
    if truth["by"] == "run":
        score["routes"] = routes(truth, said, examples)
        score["tables"], by_distance = tables(truth, said, examples, hops or label(truth, said))
    score["calls"] = calls(truth, said, examples)
    if truth["by"] == "run":
        score["layers"] = by_distance
    return {k: dict(sorted(v.items())) for k, v in score.items()}, examples


# What label() writes for each table, and the layer it stands for.
MARKS = {"0": "0", "1": "1", "2": "2", "3": "3+", "s": "∞", "p": "∞", "n": "∞"}


def label(truth: dict, said: Said) -> list[str]:
    """How many calls lie between a request's handler and the code that uses
    a table: one mark for each table of each request that was served.

    The answers do not hold which line used a table, so the places are the
    functions that reqkb says use it and that ran for this request. The calls
    are those of reqkb and those recorded, between functions that ran for this
    request: with reqkb's alone, a table missed for want of a call would never
    have a distance. The marks are kept in layers.json, so that a later version
    is scored by the same ones.

        s  no handler: the route is not found
        p  no function that ran is known to use the table; mostly the
           framework or the ORM does it by itself
        n  such a function is known, with no calls leading to it
    """
    follow, places_of = collections.defaultdict(set), collections.defaultdict(set)
    for path, line, to, to_line, *_ in truth["calls"]:
        follow[said.around(path, line)].add(said.around(to, to_line))
    for row in said.rows["calls"]:
        follow[row["from"]].add(row["to"])
    for kind in ("reads", "writes", "mentions"):
        for row in said.rows[kind]:
            if row["from"] in said.code:
                places_of[named(row["to"].removeprefix("table:"))].add(row["from"])
    around = functools.lru_cache(None)(said.around)  # the same lines run for many requests
    out = []
    for served in truth["served"]:
        starts = {to for e in said.entries(served["method"], served["route"]) for to in said.next[e] if to in said.code}
        ran = {around(path, line) for path, line in spread(served["lines"])}
        # The way to a constructor or a method may lead over the class.
        walked = ran | {one.rpartition(".")[0] for one in ran if "." in one.rpartition("::")[2]}
        found = distances(starts, lambda nodes: ((a, b) for a in nodes for b in sorted(follow[a] & walked)))
        marks = ""
        for table in sorted({t for _, t, _ in served["tables"]}):
            known = places_of[named(table)] & ran
            hops = min((found[place][0] for place in known if place in found), default=None)
            marks += "s" if not starts else "p" if not known else "n" if hops is None else str(min(hops, 3))
        out.append(marks)
    return out


def routes(truth: dict, said: Said, examples: dict) -> Count:
    count, used = Count(), set()
    for method, route, own in truth["routes"]:
        found = said.entries(method, route)
        used.update(found)
        if own:
            count["real"] += 1
            count["found"] += bool(found)
            if not found:
                examples["routes missed"].append(f"{method} {route}")
    # HEAD and OPTIONS are not in the reference: frameworks answer them by themselves.
    unreal = [e["id"] for e, _, _ in said.routes if e["id"] not in used and e["method"] not in ("HEAD", "OPTIONS")]
    examples["routes that do not exist"] += unreal
    count["wrong"] = len(unreal)
    return count


def tables(truth: dict, said: Said, examples: dict, hops: list[str]) -> tuple[Count, dict]:
    count, layers = Count(), {name: Count(real=0, sure=0, maybe=0, missed=0) for name in LAYERS}
    of_project = {(method, plain(route)) for method, route, own in truth["routes"] if own}
    for served, marks in zip(truth["served"], hops, strict=True):
        entries = said.entries(served["method"], served["route"])
        # The tables of a route that is not found are missed as well. If they
        # were left out, finding more routes could lower the score.
        if not entries and not of_project & {(m, plain(served["route"])) for m in ("ANY", served["method"])}:
            continue
        name = f"{served['method']} {served['route']}"
        real = {(how, named(table)): own for how, table, own in served["tables"]}
        have = {k: r for e in entries for k, r in said.tables[e].items()}
        any_, sure = {t for _, t in have}, {t for (how, t), r in have.items() if how != "mention" and r["basis"] == "certain"}
        by_itself = {t for (_, t), own in real.items() if own}
        for table, mark in zip(map(named, sorted({t for _, t, _ in served["tables"]})), marks, strict=True):
            how = "sure" if table in sure else "maybe" if table in any_ else "missed"
            count["real"] += 1
            count[how] += 1
            layers[MARKS[mark]]["real"] += 1
            layers[MARKS[mark]][how] += 1
            count["own real"] += table in by_itself
            if table in by_itself:
                count["own " + how] += 1
            if how == "missed":
                silent = not said.flagged(entries)
                count["missed silently"] += silent
                examples["tables missed" if table in by_itself else "tables missed, fetched by the ORM"].append(
                    f"[{mark}] {name}: {table}{' (silently)' if silent else ''}")
        for how, table in real:
            if how == "write":
                count["writes real"] += 1
                count["writes found"] += ("write", table) in have
        ran = spread(served["lines"])
        for (how, table), row in have.items():
            if how == "mention" or row["basis"] != "certain":
                continue
            if (how, table) in real:
                count["said seen"] += 1
            elif row["at"] and all(p in ran for p in places(row)):
                count["said doubtful"] += 1
                examples["tables doubtful"].append(f"{name}: {how} {table} at {row['at'][0]}")
            else:
                count["said untested"] += 1
    return count, {name: dict(found) for name, found in layers.items()}


def calls(truth: dict, said: Said, examples: dict) -> Count:
    count = Count()
    compiled = truth["by"] == "compiler"
    pairs, seen, told = {}, set(), collections.defaultdict(set)
    for one in truth["calls"]:
        if compiled:
            path, line, start, to, to_line, name, kind = one
            direct, new = True, kind == "constructor"
        else:
            path, line, to, to_line, name, direct = one
            start, new = line, name.endswith("__init__")
        a, b = said.around(path, line), said.around(to, to_line)
        last = name.rsplit(".", 1)[-1]
        seen.add((a, b))
        for at in (line, start):
            told[path, at].add(b)
        if new:  # the class or its constructor
            other = b + ".constructor" if compiled else b.rsplit(".", 1)[0]
            seen.add((a, other))
            told[path, line].add(other)
        if b.startswith("file:") or compiled and name and re.sub(r"@\d+$", "", b).rsplit("::", 1)[-1].rsplit(".", 1)[-1] != name:
            # Lambdas and comprehensions are part of the function around them.
            if compiled or direct and "<" not in last:
                count["real"] += 1
                count["missed"] += 1
                examples["calls missed"].append(f"{path}:{line} > {to}:{to_line} {name} (definition not known)")
            continue
        if direct and a != b:
            pairs[a, b] = f"{path}:{line}", last, new
    if not compiled:
        through_decorators(pairs, seen, said)
    for (a, b), (at, last, new) in pairs.items():
        if a == b:
            continue
        found = said.links.get((a, b))
        if found is None and new:
            found = said.links.get((a, b + ".constructor" if compiled else b.rsplit(".", 1)[0]))
        how = "sure" if found else "maybe" if found is False else "missed"
        if how == "missed" and last.startswith("__") and last != "__init__":
            continue  # called by an operator or the language itself
        count["real"] += 1
        count[how] += 1
        if how == "missed":
            examples["calls missed"].append(f"{at} > {b.partition(':')[2]}")
    ran = set() if compiled else spread(truth["lines"])
    ever = {b for _, b in seen}
    for row in said.rows["calls"]:
        if row["way"] != "call" or row["basis"] != "certain":
            continue
        at = places(row)
        if (row["from"], row["to"]) in seen:
            count["said seen"] += 1
        elif at and (all(told.get(p) for p in at) if compiled else row["to"] in ever and all(p in ran for p in at)):
            count["said doubtful"] += 1
            examples["calls doubtful"].append(f"{row['at'][0]} > {row['to'].partition(':')[2]}")
        else:
            count["said untested"] += 1
    return count


def through_decorators(pairs: dict, seen: set, said: Said) -> None:
    """A decorator of the project stands between a caller and a function:
    caller > wrapper > function is the call reqkb should tell. Which function
    a wrapper led to is only known where it stands before a single one."""
    into = collections.defaultdict(set)
    wrapped = set()
    for wrapper, to in pairs:
        name = wrapper.split("::")[-1]
        if wrapper in said.code and "." in name and re.search(
                r"@(\w+\.)*" + re.escape(name.split(".")[0]) + r"\b", said.decorators(to)):
            into[wrapper].add(to)
            wrapped.add((wrapper, to))
    for _ in range(3):  # decorators on decorators
        for wrapper in list(into):
            for one in list(into[wrapper]):
                into[wrapper] |= into.get(one, set())
    for a, wrapper in list(seen):
        seen.update((a, to) for to in into.get(wrapper, ()))
    for (a, wrapper), (at, _, _) in list(pairs.items()):
        if (a, wrapper) not in wrapped and len(into.get(wrapper, ())) == 1:
            to = next(iter(into[wrapper]))
            pairs.setdefault((a, to), (at, to.rsplit("::", 1)[-1].rsplit(".", 1)[-1], False))
    for pair in [p for p in pairs if p in wrapped or p[1] in into]:
        del pairs[pair]


# --- telling ------------------------------------------------------------

def share(count: dict, *keys: str) -> str:
    total = count.get("real", 0)
    return f"{100 * sum(count.get(k, 0) for k in keys) / total:.1f}%" if total else "-"


# What must not fall, and what must not rise, on a held-out project.
UP = {"routes": ("found",), "tables": ("sure", "writes found"), "calls": ("sure",)}
DOWN = {"routes": ("wrong",), "tables": ("missed", "missed silently", "said doubtful"), "calls": ("missed", "said doubtful")}


def worse(name: str, now: dict, before: dict) -> list[str]:
    if "error" in now:
        return [] if "error" in before else [f"{name}: {now['error']}"]
    found = []
    for kind in UP.keys() & now.keys():
        new = now[kind]
        old = before.get(kind)
        if not old:
            continue
        found += [f"{name}: {kind} {k} {old.get(k, 0)} -> {new.get(k, 0)}" for k in UP[kind] if new.get(k, 0) < old.get(k, 0)]
        found += [f"{name}: {kind} {k} {old.get(k, 0)} -> {new.get(k, 0)}" for k in DOWN[kind] if new.get(k, 0) > old.get(k, 0)]
    return found


def layers(results: dict, names: set[str]) -> dict[str, dict]:
    """The tables of these projects together, by distance from the handler."""
    total = {name: Count(real=0, sure=0, maybe=0, missed=0) for name in LAYERS}
    for project in names:
        for name, found in results.get(project, {}).get("layers", {}).items():
            total[name].update(found)
    return {name: dict(found) for name, found in total.items()}


def layer_table(results: dict, before: dict, projects: list[dict]) -> str:
    """Compares only projects that both sides have."""
    lines = ["| calls from handler to table | use | tables | certain | maybe | missed |", "| --- | --- | --- | --- | --- | --- |"]
    for use in ("development", "held-out"):
        names = {p["name"] for p in projects if p["use"] == use and "layers" in results.get(p["name"], {})}
        both = {n for n in names if "layers" in before.get(n, {})} == names
        now, old = layers(results, names), layers(before, names)
        for name in LAYERS:
            if not now[name]["real"]:
                continue
            cells = []
            for key in ("sure", "maybe", "missed"):
                new, was = (f"{side[name][key]} ({share(side[name], key)})" for side in (now, old))
                cells.append(new if not both or was == new else f"{was} → **{new}**")
            lines.append(f"| {name} | {use} | {now[name]['real']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) if len(lines) > 2 else ""


def table(results: dict, before: dict, projects: list[dict]) -> str:
    lines = ["| project | use | routes | tables: certain | tables: maybe | tables: missed | writes | calls | wrong routes / doubtful tables / calls | seconds |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for p in projects:
        now, old = results.get(p["name"]), before.get(p["name"], {})
        if now is None:
            continue
        if "error" in now:
            lines.append(f"| {p['name']} | {p['use']} | {now['error']} |" + " |" * 7)
            continue

        def cell(kind, tell):
            if kind not in now:
                return "-"
            new, was = tell(now[kind]), tell(old[kind]) if kind in old else None
            return new if was in (None, new) else f"{was} → **{new}**"
        lines.append(f"| {p['name']} | {p['use']} | " + " | ".join([
            cell("routes", lambda c: f"{c.get('found', 0)}/{c.get('real', 0)}"),
            cell("tables", lambda c: share(c, "sure")), cell("tables", lambda c: share(c, "maybe")),
            cell("tables", lambda c: share(c, "missed")),
            cell("tables", lambda c: f"{c.get('writes found', 0)}/{c.get('writes real', 0)}"),
            cell("calls", lambda c: share(c, "sure")),
            " / ".join([cell("routes", lambda c: str(c.get("wrong", 0))),
                        cell("tables", lambda c: str(c.get("said doubtful", 0))),
                        cell("calls", lambda c: str(c.get("said doubtful", 0)))]),
            str(now["seconds"])]) + " |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("names", nargs="*", help="projects of repos.json; all of them by default")
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("SELFEVAL_CACHE", ROOT / ".reqkb" / "selfeval")),
                    help="where the projects are cloned")
    ap.add_argument("--examples", type=int, default=0, metavar="N", help="show N of each kind (development projects only)")
    ap.add_argument("--against", type=Path, default=HERE / "results.json", help="the scores to compare with")
    ap.add_argument("--write", action="store_true", help="keep the scores in results.json")
    ap.add_argument("--label", action="store_true", help="work out the distances of layers.json again")
    ap.add_argument("--jobs", type=int, default=2)
    args = ap.parse_args()
    projects = json.loads((HERE / "repos.json").read_text(encoding="utf-8"))
    unknown = set(args.names) - {p["name"] for p in projects}
    if unknown:
        ap.error(f"not in repos.json: {', '.join(sorted(unknown))}")
    chosen = [p for p in projects if not args.names or p["name"] in args.names]
    kept = HERE / "results.json"
    before = json.loads(args.against.read_text(encoding="utf-8")) if args.against.exists() else {}
    args.cache = args.cache.resolve()  # reqkb runs in a folder of its own
    args.cache.mkdir(parents=True, exist_ok=True)

    marks = HERE / "layers.json"
    labels = json.loads(marks.read_text(encoding="utf-8")) if marks.exists() else {}
    if args.label and os.environ.get("REQKB_CODE"):
        ap.error("the distances have to come from this checkout: run --label without REQKB_CODE")

    def one(project: dict) -> tuple[str, dict, dict]:
        with gzip.open(HERE / "truth" / f"{project['name']}.json.gz", "rt", encoding="utf-8") as f:
            truth = json.load(f)
        if truth["commit"] != project["commit"]:
            raise RuntimeError(f"{project['name']}: truth/ is of another commit")
        (where, commit), out = checkout(project, args.cache), args.cache / f"{project['name']}.jsonl"
        started = time.time()
        if why := export(project, where, commit, out):
            return project["name"], {"error": why}, {}
        seconds = round(time.time() - started)
        said, name = Said(out, where), project["name"]
        if truth["by"] == "run" and (args.label or labels.get(name, {}).get("commit") != project["commit"]):
            labels[name] = {"commit": project["commit"], "hops": label(truth, said)}
        score, examples = compare(truth, said, labels.get(name, {}).get("hops"))
        return project["name"], {**score, "seconds": seconds}, examples

    results, shown = {}, {}
    with ThreadPoolExecutor(args.jobs) as pool:
        for name, score, examples in pool.map(one, chosen):
            results[name], shown[name] = score, examples
    if by_layer := layer_table(results, before, chosen):
        print(by_layer, end="\n\n")
    print(table(results, before, chosen))
    if args.examples:
        pick = random.Random(0)
        for p in chosen:
            if p["use"] == "held-out":
                print(f"\n{p['name']}: held out, no examples")
                continue
            for kind, found in shown[p["name"]].items():
                if found:
                    print(f"\n{p['name']}, {kind}: {len(found)}")
                    print(*("  " + x for x in pick.sample(found, min(args.examples, len(found)))), sep="\n")
    bad = [w for p in chosen for w in worse(p["name"], results[p["name"]], before.get(p["name"], {}))]
    if bad:
        print("\nWorse than before:", *bad, sep="\n- ")
    if args.label:
        marks.write_text("{\n" + ",\n".join(
            f" {json.dumps(p['name'])}: {json.dumps(labels[p['name']])}" for p in projects if p["name"] in labels)
            + "\n}\n", encoding="utf-8")
    if args.write:
        merged = {**(json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else {}), **results}
        kept.write_text(json.dumps({p["name"]: merged[p["name"]] for p in projects if p["name"] in merged},
                                   indent=1, sort_keys=False) + "\n", encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
