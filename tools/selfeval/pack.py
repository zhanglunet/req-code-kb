"""Turn what was recorded into the reference answers of one project.

    python pack.py <name> <commit> <out.json.gz> <dir of evtrace files> [sqlite|postgres]
    python pack.py <name> <commit> <out.json.gz> <file of tscalls.cjs>

Needs sqlglot, to read the tables out of the SQL. Neither the SQL nor any
source code is kept, only places, names of tables and routes. Knows nothing
about reqkb.
"""
import collections
import glob
import gzip
import json
import os
import re
import sys

# Tables of the framework and the database itself.
IGNORED = re.compile(r"^(django_(session|content_type|migrations)|sqlite_|pg_|alembic|information_schema)")
NO_TABLE = re.compile(r"\s*((RELEASE |ROLLBACK TO )?SAVEPOINT|BEGIN|COMMIT|ROLLBACK|PRAGMA|SET |SHOW )", re.IGNORECASE)


def tables(sql: str, dialect: str) -> tuple[set, set]:
    """What a statement does to tables: all of it, and what the ORM added."""
    import sqlglot
    from sqlglot import exp

    if NO_TABLE.match(sql):
        return set(), set()
    try:
        tree = sqlglot.parse_one(re.sub(r"%\(\w+\)s|%s", "NULL", sql), read=dialect)
    except sqlglot.errors.SqlglotError:
        unread.append(sql[:100])
        return set(), set()
    if not isinstance(tree, (exp.Query, exp.Insert, exp.Update, exp.Delete)):
        return set(), set()
    named = [t.name for t in tree.find_all(exp.Table)]
    inner = {c.alias for c in tree.find_all(exp.CTE)}
    found = {("read", t) for t in named if t not in inner}
    if not isinstance(tree, exp.Query) and (target := tree.this and tree.this.find(exp.Table)):
        found.add(("write", target.name))
        if named.count(target.name) == 1:
            found.discard(("read", target.name))
    # "JOIN users AS users_1" is how SQLAlchemy fills in a relation by itself.
    joined = {m for m in re.findall(r"JOIN \W?(\w+)\W? AS \1_\d+", sql)}
    return found, {(how, t) for how, t in found if how == "read" and t in joined}


unread: list[str] = []


def ranges(lines: set[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for n in sorted(lines):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def from_run(folder: str, dialect: str) -> dict:
    seen = collections.defaultdict(set)
    deep = lambda x: tuple(map(deep, x)) if isinstance(x, list) else x
    for path in glob.glob(os.path.join(folder, "*.json")):
        with open(path) as f:
            for key, rows in json.load(f).items():
                seen[key] |= set(map(deep, rows))
    known, served = {}, {}
    for context in seen["served"]:
        served[context] = {"all": set(), "own": set(), "lines": collections.defaultdict(set)}
    for context, sql, _, fetched in seen["sql"]:
        if sql not in known:
            known[sql] = tables(sql, dialect)
        found, added = known[sql]
        served[context]["all"] |= found
        served[context]["own"] |= set() if fetched else found - added
    ran = collections.defaultdict(set)
    for context, path, line in seen["lines"]:
        ran[path].add(line)
        if context:
            served[context]["lines"][path].add(line)
    calls = set()
    for path, line, caller, to, to_line, name, direct in seen["edges"]:
        inner = name.rsplit(".", 1)[-1]
        if caller != "<module>" and not inner.startswith("<"):
            calls.add((path, line, to, to_line, name, direct))
    return {
        "by": "run",
        "routes": sorted([method, route, bool(module)] for methods, route, module in seen["routes"] for method in methods),
        "served": [{"method": m, "route": r,
                    "tables": sorted([how, t, (how, t) in v["own"]] for how, t in v["all"] if not IGNORED.match(t)),
                    "lines": {p: ranges(n) for p, n in sorted(v["lines"].items())}}
                   for (m, r), v in sorted(served.items())],
        "calls": sorted(map(list, calls)),
        "lines": {p: ranges(n) for p, n in sorted(ran.items())},
    }


def main() -> None:
    name, commit, out, source, *dialect = sys.argv[1:]
    if os.path.isdir(source):
        truth = from_run(source, dialect[0] if dialect else "sqlite")
    else:
        with open(source) as f:
            truth = {"by": "compiler", "calls": sorted(json.load(f)["calls"])}
    truth = {"name": name, "commit": commit, **truth}
    text = json.dumps(truth, separators=(",", ":"), ensure_ascii=False).encode()
    with open(out, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z:
        z.write(text)
    print(name, {k: len(v) for k, v in truth.items() if isinstance(v, (list, dict))}, "SQL not read:", len(unread), unread[:2])


if __name__ == "__main__":
    main()
