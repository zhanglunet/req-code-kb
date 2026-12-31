"""The knowledge graph of open-source projects on the site (site/graph/).

    python tools/site_graph.py <cache folder>                # every project
    python tools/site_graph.py <cache folder> healthchecks   # only these again
    python tools/site_graph.py <cache folder> --jobs 4       # at the same time, about 4 GB each

The projects are those of the self-evaluation (tools/selfeval/repos.json)
and those of site/graph/more.json, which has the same fields; one with
"graph": false is left out. To add one, add
a line there and run this with its name. Each is cloned with its history,
``reqkb export`` runs on it, and its facts are kept in a smaller form, one
file each, with places as links to the project on GitHub. No source code is
kept: neither the expressions of calls that were not found nor the summaries
of files are taken over.

Needs requirements-treesitter.txt, and a Python at least as new as the
newest syntax in the projects (3.14 now). Run again after a change to what
reqkb finds, and commit the result.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "graph"
# Commits of these projects name the pull request or issue they belong to.
ID = r"#\d+"
# In this order, a new version of reqkb changes few of the numbers: files and
# requirements stay as they are, and what is new in the code has no name of
# its own and comes last there. Git then keeps only the difference.
KINDS = ("file", "requirement", "code", "table", "entry")
EDGES = ("runs", "calls", "uses", "reads", "writes", "alters", "mentions", "changed")
BASIS = {"certain": 1, "possible": 0}
MANIFEST = re.compile(r"(?:^|/)(?:pyproject\.toml|Pipfile|requirements[^/]*\.txt|package\.json)$")
# Not what the program itself needs to run.
ASIDE = re.compile(r"(?:^|/)(?:tests?|examples?|docs?|fixtures|node_modules)/|requirements[^/]*(?:dev|test|doc)[^/]*\.txt$", re.I)
LICENSES = (("AGPL-3.0", "AFFERO GENERAL PUBLIC LICENSE"), ("GPL-3.0", "GNU GENERAL PUBLIC LICENSE"),
            ("Apache-2.0", "Apache License"), ("MIT", "Permission is hereby granted, free of charge"),
            ("BSD-3-Clause", "Neither the name of"), ("BSD-2-Clause", "Redistribution and use in source"))


def projects() -> list[dict]:
    return [p for path in (ROOT / "tools/selfeval/repos.json", OUT / "more.json")
            for p in json.loads(path.read_text(encoding="utf-8")) if p.get("graph", True)]


def run(*command, cwd: Path | None = None, env: dict | None = None) -> str:
    done = subprocess.run([str(c) for c in command], cwd=cwd, env=env, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError((done.stderr.strip() or "failed").splitlines()[-1])
    return done.stdout


def export(project: dict, repo: Path) -> list[dict]:
    if not (repo / ".git").exists():
        run("git", "clone", "-q", "--no-checkout", project["url"], repo)
    if subprocess.run(["git", "-C", repo, "cat-file", "-e", project["commit"]], capture_output=True).returncode:
        run("git", "-C", repo, "fetch", "-q", "origin", project["commit"])
    run("git", "-C", repo, "checkout", "-q", "--detach", "-f", project["commit"])
    languages = [x for name in project.get("languages", ()) for x in ("--language", name)]
    with tempfile.TemporaryDirectory() as fresh:
        out = Path(fresh) / "facts.jsonl"
        run(sys.executable, "-m", "reqkb", "export", "--repo", repo, "--commit", project["commit"],
            "--system", project["name"], "--release", project["commit"][:7], "--id", ID,
            "--db", Path(fresh) / "atoms.sqlite", "--out", out, *languages,
            cwd=fresh, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"})
        return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]


# --- a smaller form --------------------------------------------------------

def split(place: str) -> tuple[str, int]:
    path, _, line = place.rpartition(":")
    return (path, int(line)) if path and line.isdigit() else (place, 0)


def pack(project: dict, rows: list[dict]) -> dict:
    """Things are numbered through, kind after kind; relations are
    ``from, to, sure, way, places``. A place is a line of the file that
    ``from`` is in, or else ``[file, line]``."""
    header, rows = rows[0], rows[1:]
    things = {kind: [r for r in rows if r["type"] == kind] for kind in KINDS}
    number, home = {}, []
    for kind in KINDS:
        for row in things[kind]:
            number[row["id"]] = len(number)
    path_of = {row["id"][5:]: number[row["id"]] for row in things["file"]}

    def place(row: dict) -> list:
        path, line = split(row["at"][0]) if row["at"] else ("", 0)
        return [path_of.get(path, -1), line]

    lists = {
        "file": [[r["id"][5:], int(r["analysed"])] for r in things["file"]],
        "entry": [[r["name"], r.get("method", ""), r["kind"], r["framework"], *place(r), r.get("trigger", ""),
                   r["id"]] for r in things["entry"]],
        "code": [[r["name"], *place(r), r["end"], *_number_of_same(r)] for r in things["code"]],
        "table": [[r["name"], r["model"] or "", *place(r), int(r["named_by_rule"])] for r in things["table"]],
        "requirement": [[r["name"], r["title"], r["commits"]] for r in things["requirement"]],
    }
    # The file each thing is in, by number; places there need only a line.
    inside = {"entry": 4, "code": 1, "table": 2}
    for kind in KINDS:
        for short in lists[kind]:
            home.append(len(home) if kind == "file" else short[inside[kind]] if kind in inside else -1)
    entries = {number[row["id"]] for row in things["entry"]}
    ways, edges = [""], {}
    for kind in EDGES:
        found = []
        for r in (r for r in rows if r["type"] == kind):
            start, end = number[r["from"]], number[r["to"]]
            way = r.get("way", "")
            if way not in ways:
                ways.append(way)
            places = []
            # What an entry reads is told by the functions on its way.
            if kind not in ("reads", "writes", "alters", "mentions") or start not in entries:
                for at in r["at"]:
                    path, line = split(at)
                    file = path_of.get(path, -1)
                    places.append(line if file == home[start] else [file, line])
            found.append([start, end, BASIS[r["basis"]], ways.index(way), *([places] if places else [])])
        edges[kind] = sorted(found, key=lambda e: e[:2])
    unknown = [[r["reason"], number.get(r.get("from"), -1), *(place(r) if r["at"] else [-1, 0])]
               for r in rows if r["type"] == "unknown" and r["reason"] != "file"]
    return {"name": project["name"], "url": project["url"].removesuffix(".git"), "commit": header["commit"],
            "date": header["commit_date"], "languages": header["languages"], "counts": header["counts"],
            "ways": ways, **{kind: lists[kind] for kind in KINDS}, "edges": edges, "unknown": unknown}


def _number_of_same(row: dict) -> list[int]:
    """Which one of several with this name in the file, from the second on."""
    found = re.search(r"@(\d+)$", row["id"])
    return [int(found[1])] if found and not row["name"].endswith(found[0]) else []


def write(path: Path, data: dict) -> None:
    """A line for each thing and relation, so that Git can keep only what
    changed between two versions."""
    def dump(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def block(value) -> str:
        if isinstance(value, list) and value and isinstance(value[0], (list, dict)):
            return "[\n" + ",\n".join(map(dump, value)) + "\n]"
        return dump(value)

    parts = [f"{dump(key)}:" + ("{\n" + ",\n".join(f"{dump(k)}:{block(v)}" for k, v in value.items()) + "\n}"
                                if key == "edges" else block(value)) for key, value in data.items()]
    path.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")


# --- what a project is built with -----------------------------------------

def requirement(text: str) -> tuple[str, str] | None:
    """Name and version of a Python requirement."""
    found = re.match(r"\s*([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*([^;#@]*)", text)
    return (re.sub(r"[-_.]+", "-", found[1]).lower(), found[2].strip(" ()\\")) if found else None


def declared(path: str, text: str) -> list[tuple[str, str, str]]:
    """Ecosystem, name and version of what a manifest needs at run time."""
    if path.endswith("package.json"):
        needs = json.loads(text).get("dependencies") or {}
        return [("npm", name, version) for name, version in needs.items()
                # Its own packages.
                if not re.match(r"(?:workspace|file|link|portal):", version)]
    if path.endswith(".txt"):
        found = [requirement(line) for line in text.splitlines()
                 if line.strip() and not line.lstrip().startswith(("#", "-"))]
        return [("PyPI", *one) for one in found if one and "://" not in one[1]]
    import tomllib  # Python 3.11; the tests run on 3.10 too
    data = tomllib.loads(text)
    if path.endswith("Pipfile"):
        tables = data.get("packages", {})
        listed = []
    else:
        tables = {k: v for k, v in data.get("tool", {}).get("poetry", {}).get("dependencies", {}).items()
                  if k != "python"}
        listed = data.get("project", {}).get("dependencies", [])
    return [("PyPI", *one) for one in map(requirement, listed) if one] + [
        ("PyPI", requirement(name)[0], v if isinstance(v, str) else v.get("version", ""))
        for name, v in tables.items()]


def libraries(repo: Path) -> dict[tuple[str, str], list[str]]:
    """Each library once, with its version and where it is declared."""
    found = {}
    names = set()
    paths = [p for p in run("git", "-C", repo, "ls-files").splitlines() if MANIFEST.search(p) and not ASIDE.search(p)]
    for path in sorted(paths, key=lambda p: (p.count("/"), p)):
        text = (repo / path).read_text(encoding="utf-8")
        if path.endswith("package.json"):
            names.add(json.loads(text).get("name"))
        for kind, name, version in declared(path, text):
            found.setdefault((kind, name), [version, path])
    return {key: value for key, value in found.items() if key[1] not in names}


def license_of(repo: Path) -> list[str]:
    path = next(p for p in sorted(repo.iterdir()) if re.match(r"licen[cs]e", p.name, re.I))
    text = path.read_text(encoding="utf-8")
    # Look at the start: the AGPL ends with advice that names others.
    return [next(name for name, mark in LICENSES if mark in text[:3000]), path.name]


# --- all together ----------------------------------------------------------

def one(project: dict, cache: Path) -> str:
    repo = cache / project["name"]
    data = pack(project, export(project, repo))
    data["license"] = license_of(repo)
    data["libraries"] = [[*key, *value] for key, value in sorted(libraries(repo).items())]
    write(OUT / f"{project['name']}.json", data)
    counts = data["counts"]
    return f"{project['name']}: " + " ".join(f"{kind} {counts.get(kind, 0)}" for kind in KINDS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ap.add_argument("cache", type=Path)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--jobs", type=int, default=2)
    args = ap.parse_args()
    known = {p["name"]: p for p in projects()}
    if wrong := set(args.names) - set(known):
        ap.error("没有这个项目：" + "、".join(sorted(wrong)))
    args.cache.mkdir(parents=True, exist_ok=True)
    failed = Counter()

    def attempt(name: str) -> None:
        try:
            print(one(known[name], args.cache.resolve()), flush=True)
        except Exception as exc:  # the other projects go on
            failed[name] += 1
            print(f"{name}: 没有生成，{exc}", file=sys.stderr, flush=True)

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(attempt, args.names or known))
    if not args.names:
        for path in OUT.glob("*.json"):
            if path.stem not in known and path.name not in ("more.json", "about.json"):
                path.unlink()
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
